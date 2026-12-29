"""Centralized per-run resource budget enforcement, reservation, and metrics aggregation."""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
import time
from typing import Literal
from uuid import UUID

from backend.adapters.llm import LLMAdapterError, LLMRequest, LLMResponse
from backend.core.orchestrator.execution_policy import ExecutionPolicy
from backend.core.orchestrator.pricing import PricingCatalog
from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import ErrorCode, RunStatus, ServiceType
from backend.schemas.metrics import (
    AggregateMetricBreakdown,
    AttemptMetricRecord,
    BudgetSnapshot,
    RunExecutionSummary,
)

_COST_EPSILON = 1e-12
DEFAULT_COMPLETION_TOKEN_CAP = 4096


class BudgetExceededError(LLMAdapterError):
    """Structured non-retryable error raised when a run execution limit is reached."""

    def __init__(
        self,
        message: str,
        *,
        error_code: ErrorCode,
        limit_type: str,
        limit: int | float | None,
        consumed: int | float | None,
        requested: int | float | None = None,
        unit: str,
        reason: str | None = None,
    ) -> None:
        self.limit_type = limit_type
        self.limit = limit
        self.consumed = consumed
        self.requested = requested
        self.unit = unit
        self.reason = reason
        details: dict[str, str | int | float | None] = {
            "limit_type": limit_type,
            "limit": limit,
            "consumed": consumed,
            "unit": unit,
        }
        if requested is not None:
            details["requested"] = requested
        if reason is not None:
            details["reason"] = reason
        super().__init__(
            message,
            error_code=error_code,
            retryable=False,
            details=details,  # type: ignore[arg-type]
        )

    def to_details(self) -> dict[str, str | int | float | None]:
        """Return safe, non-sensitive structured details for ErrorResponse."""
        assert self.details is not None
        return dict(self.details)  # type: ignore[return-value]


@dataclass(frozen=True)
class AttemptAttribution:
    """Identifies the active step attempt for LLM and tool attribution."""

    step_id: str
    agent_id: str
    attempt: int


@dataclass
class _AttemptAccumulator:
    step_id: str
    agent_id: str
    attempt: int
    status: Literal["success", "failed", "cancelled"] = "failed"
    error_code: ErrorCode | None = None
    provider: str | None = None
    model_name: str | None = None
    duration_ms: float | None = None
    llm_duration_ms: float = 0.0
    reported_prompt_tokens: int = 0
    reported_completion_tokens: int = 0
    reported_total_tokens: int = 0
    estimated_tokens: int = 0
    unknown_usage_calls: int = 0
    has_reported_usage: bool = False
    llm_calls: int = 0
    tool_calls: int = 0
    known_cost_usd: float = 0.0
    unknown_cost_calls: int = 0
    has_known_cost: bool = False
    is_mock: bool = False


@dataclass(frozen=True)
class LLMReservation:
    """Provisional pre-call reservation reconciled once the provider responds or fails."""

    attribution: AttemptAttribution | None
    reserved_tokens: int
    reserved_cost_usd: float
    effective_max_tokens: int | None
    provider: str | None
    model: str | None
    started_monotonic: float


current_run_tracker: ContextVar["RunBudgetTracker | None"] = ContextVar(
    "mase_current_run_tracker", default=None
)
current_attempt_attribution: ContextVar[AttemptAttribution | None] = ContextVar(
    "mase_current_attempt_attribution", default=None
)


def estimate_request_tokens(request: "LLMRequest") -> int:
    """Conservatively estimate prompt tokens (~4 chars/token) before an LLM call."""
    return sum(max(1, len(msg.content) // 4) for msg in request.messages)


class RunBudgetTracker:
    """Own and enforce all resource budgets and metrics for a single run_id."""

    def __init__(
        self,
        *,
        run_id: UUID,
        service: ServiceType,
        plan_id: str | None,
        policy: ExecutionPolicy,
        pricing: PricingCatalog | None = None,
    ) -> None:
        self.run_id = run_id
        self.service = service
        self.plan_id = plan_id
        self.policy = policy
        self.pricing = pricing if pricing is not None else PricingCatalog.from_env()
        self._started_monotonic = time.perf_counter()
        self._lock = asyncio.Lock()

        self._llm_calls_started = 0
        self._llm_calls_completed = 0
        self._llm_calls_failed = 0
        self._llm_calls_blocked = 0

        self._tool_calls_started = 0
        self._tool_calls_completed = 0
        self._tool_calls_failed = 0
        self._tool_calls_blocked = 0

        self._in_flight_llm_calls = 0
        self._reserved_tokens = 0
        self._reserved_cost_usd = 0.0

        self._reported_prompt_tokens = 0
        self._reported_completion_tokens = 0
        self._reported_total_tokens = 0
        self._estimated_prompt_tokens = 0
        self._estimated_completion_tokens = 0
        self._estimated_total_tokens = 0
        self._unknown_usage_responses = 0
        self._unknown_usage_failures = 0

        self._known_cost_usd = 0.0
        self._unknown_cost_responses = 0
        self._unknown_cost_failures = 0
        self._has_synthetic_cost = False
        self._is_mock = False
        self._primary_provider: str | None = None
        self._primary_model: str | None = None

        self._llm_duration_ms = 0.0
        self._retry_wait_ms = 0.0

        self._attempts: dict[tuple[str, int], _AttemptAccumulator] = {}
        self._attempt_order: list[tuple[str, int]] = []
        self._limit_exceeded: str | None = None
        self._termination_reason: str | None = None

    def elapsed_seconds(self) -> float:
        """Return monotonic elapsed wall-clock seconds since run tracker creation."""
        return max(0.0, time.perf_counter() - self._started_monotonic)

    def remaining_run_seconds(self) -> float | None:
        """Return remaining global run timeout in seconds, or None if unbounded."""
        if self.policy.run_timeout_seconds is None:
            return None
        return max(0.0, self.policy.run_timeout_seconds - self.elapsed_seconds())

    def record_retry_wait(self, wait_seconds: float) -> None:
        if wait_seconds > 0:
            self._retry_wait_ms += wait_seconds * 1000.0

    def note_limit_exceeded(self, error_code: ErrorCode, reason: str) -> None:
        if self._limit_exceeded is None:
            self._limit_exceeded = error_code.value
            self._termination_reason = reason

    def _get_or_create_attempt(
        self, attribution: AttemptAttribution | None
    ) -> _AttemptAccumulator | None:
        if attribution is None:
            return None
        key = (attribution.step_id, attribution.attempt)
        acc = self._attempts.get(key)
        if acc is None:
            acc = _AttemptAccumulator(
                step_id=attribution.step_id,
                agent_id=attribution.agent_id,
                attempt=attribution.attempt,
            )
            self._attempts[key] = acc
            self._attempt_order.append(key)
        return acc

    def start_attempt(self, step_id: str, agent_id: str, attempt: int) -> None:
        self._get_or_create_attempt(
            AttemptAttribution(step_id=step_id, agent_id=agent_id, attempt=attempt)
        )

    def _committed_tokens(self) -> int:
        return self._reported_total_tokens + self._estimated_total_tokens

    def _effective_tokens_committed_and_reserved(self) -> int:
        return self._committed_tokens() + self._reserved_tokens

    async def reserve_llm_call(
        self,
        request: "LLMRequest",
        *,
        provider: str | None,
        model: str | None,
    ) -> LLMReservation:
        """Check limits, optionally clamp max_tokens, and reserve budget before an LLM call."""
        attribution = current_attempt_attribution.get()
        async with self._lock:
            remaining_time = self.remaining_run_seconds()
            if remaining_time is not None and remaining_time <= 0.0:
                self._llm_calls_blocked += 1
                self.note_limit_exceeded(
                    ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    "Global run timeout reached before LLM call.",
                )
                raise BudgetExceededError(
                    "Global run timeout exhausted before LLM call.",
                    error_code=ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    limit_type="run_timeout_seconds",
                    limit=self.policy.run_timeout_seconds,
                    consumed=round(self.elapsed_seconds(), 4),
                    unit="seconds",
                )

            if (
                self.policy.max_llm_calls is not None
                and self._llm_calls_started >= self.policy.max_llm_calls
            ):
                self._llm_calls_blocked += 1
                self.note_limit_exceeded(
                    ErrorCode.LLM_CALL_LIMIT_EXCEEDED,
                    f"LLM call limit ({self.policy.max_llm_calls}) reached.",
                )
                raise BudgetExceededError(
                    f"Maximum LLM calls ({self.policy.max_llm_calls}) exceeded.",
                    error_code=ErrorCode.LLM_CALL_LIMIT_EXCEEDED,
                    limit_type="max_llm_calls",
                    limit=self.policy.max_llm_calls,
                    consumed=self._llm_calls_started,
                    requested=1,
                    unit="calls",
                )

            est_prompt = estimate_request_tokens(request)
            effective_max_tokens = request.max_tokens

            if self.policy.max_tokens is not None:
                if self.policy.strict_budget and self._unknown_usage_calls > 0:
                    self._llm_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.TOKEN_BUDGET_EXCEEDED,
                        "Strict token budget blocked call after unknown provider usage.",
                    )
                    raise BudgetExceededError(
                        "Token budget cannot be verified after unknown prior token consumption.",
                        error_code=ErrorCode.TOKEN_BUDGET_EXCEEDED,
                        limit_type="max_tokens",
                        limit=self.policy.max_tokens,
                        consumed=self._effective_tokens_committed_and_reserved(),
                        requested=est_prompt,
                        unit="tokens",
                        reason="unknown_provider_usage",
                    )

                committed_and_reserved = self._effective_tokens_committed_and_reserved()
                remaining_tokens = self.policy.max_tokens - committed_and_reserved
                remaining_completion = remaining_tokens - est_prompt
                if remaining_tokens <= 0 or est_prompt > remaining_tokens or remaining_completion < 1:
                    self._llm_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.TOKEN_BUDGET_EXCEEDED,
                        f"Token budget ({self.policy.max_tokens}) exceeded.",
                    )
                    raise BudgetExceededError(
                        f"Token budget ({self.policy.max_tokens}) exceeded.",
                        error_code=ErrorCode.TOKEN_BUDGET_EXCEEDED,
                        limit_type="max_tokens",
                        limit=self.policy.max_tokens,
                        consumed=committed_and_reserved,
                        requested=est_prompt + (request.max_tokens if request.max_tokens is not None else 1),
                        unit="tokens",
                    )

                if effective_max_tokens is None:
                    effective_max_tokens = min(DEFAULT_COMPLETION_TOKEN_CAP, remaining_completion)
                elif effective_max_tokens > remaining_completion:
                    effective_max_tokens = remaining_completion

            pricing = self.pricing.lookup_llm(provider, model)
            if self.policy.max_cost_usd is not None:
                if pricing is None:
                    self._llm_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.COST_BUDGET_EXCEEDED,
                        "Cost budget blocked call because model pricing is unknown.",
                    )
                    raise BudgetExceededError(
                        "Estimated cost budget cannot be enforced without model pricing.",
                        error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                        limit_type="max_cost_usd",
                        limit=self.policy.max_cost_usd,
                        consumed=round(self._known_cost_usd, 8),
                        unit="USD",
                        reason="missing_pricing",
                    )
                if self.policy.strict_budget and self._unknown_cost_calls > 0:
                    self._llm_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.COST_BUDGET_EXCEEDED,
                        "Cost budget blocked call after unknown prior cost.",
                    )
                    raise BudgetExceededError(
                        "Cost budget cannot be verified after prior unknown cost.",
                        error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                        limit_type="max_cost_usd",
                        limit=self.policy.max_cost_usd,
                        consumed=round(self._known_cost_usd, 8),
                        unit="USD",
                        reason="unknown_prior_cost",
                    )

                min_prompt_cost = pricing.calculate_cost_usd(est_prompt, 0)
                current_cost = self._known_cost_usd + self._reserved_cost_usd
                if current_cost + min_prompt_cost > self.policy.max_cost_usd + _COST_EPSILON:
                    self._llm_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.COST_BUDGET_EXCEEDED,
                        f"Cost budget (${self.policy.max_cost_usd:.6f}) exceeded.",
                    )
                    raise BudgetExceededError(
                        f"Estimated cost budget (${self.policy.max_cost_usd:.6f}) exceeded.",
                        error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                        limit_type="max_cost_usd",
                        limit=self.policy.max_cost_usd,
                        consumed=round(current_cost, 8),
                        requested=round(min_prompt_cost, 8),
                        unit="USD",
                    )

                out_rate = pricing.output_price_per_million_usd
                room_usd = max(0.0, self.policy.max_cost_usd - (current_cost + min_prompt_cost))
                if out_rate > 0:
                    affordable = int(((room_usd + _COST_EPSILON) * 1_000_000.0) // out_rate)
                    if affordable < 1:
                        self._llm_calls_blocked += 1
                        self.note_limit_exceeded(
                            ErrorCode.COST_BUDGET_EXCEEDED,
                            f"Cost budget (${self.policy.max_cost_usd:.6f}) leaves no completion room.",
                        )
                        raise BudgetExceededError(
                            f"Estimated cost budget (${self.policy.max_cost_usd:.6f}) exceeded.",
                            error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                            limit_type="max_cost_usd",
                            limit=self.policy.max_cost_usd,
                            consumed=round(current_cost, 8),
                            requested=round(pricing.calculate_cost_usd(est_prompt, 1), 8),
                            unit="USD",
                        )
                    if effective_max_tokens is None:
                        effective_max_tokens = min(DEFAULT_COMPLETION_TOKEN_CAP, affordable)
                    else:
                        effective_max_tokens = min(effective_max_tokens, affordable)
                elif effective_max_tokens is None:
                    effective_max_tokens = DEFAULT_COMPLETION_TOKEN_CAP

            reserved_tokens = est_prompt + (
                effective_max_tokens if effective_max_tokens is not None else 0
            )
            reserved_cost = (
                pricing.calculate_cost_usd(est_prompt, effective_max_tokens or 0)
                if self.policy.max_cost_usd is not None and pricing is not None
                else 0.0
            )

            self._llm_calls_started += 1
            self._in_flight_llm_calls += 1
            self._reserved_tokens += reserved_tokens
            self._reserved_cost_usd += reserved_cost
            if provider == "mock":
                self._is_mock = True
            if self._primary_provider is None and provider:
                self._primary_provider = provider
            if self._primary_model is None and model:
                self._primary_model = model

            acc = self._get_or_create_attempt(attribution)
            if acc is not None:
                acc.llm_calls += 1
                if provider == "mock":
                    acc.is_mock = True
                if acc.provider is None and provider:
                    acc.provider = provider
                if acc.model_name is None and model:
                    acc.model_name = model

            return LLMReservation(
                attribution=attribution,
                reserved_tokens=reserved_tokens,
                reserved_cost_usd=reserved_cost,
                effective_max_tokens=effective_max_tokens,
                provider=provider,
                model=model,
                started_monotonic=time.perf_counter(),
            )

    async def reconcile_llm_success(
        self,
        reservation: LLMReservation,
        response: "LLMResponse",
    ) -> None:
        """Release provisional reservation and record actual reported/estimated consumption."""
        measured_ms = (
            response.latency_ms
            if response.latency_ms is not None
            else round((time.perf_counter() - reservation.started_monotonic) * 1000.0, 2)
        )
        provider = response.provider or reservation.provider
        model = response.model or reservation.model

        async with self._lock:
            self._in_flight_llm_calls = max(0, self._in_flight_llm_calls - 1)
            self._reserved_tokens = max(0, self._reserved_tokens - reservation.reserved_tokens)
            self._reserved_cost_usd = max(
                0.0, self._reserved_cost_usd - reservation.reserved_cost_usd
            )
            self._llm_calls_completed += 1
            self._llm_duration_ms += measured_ms
            if provider == "mock":
                self._is_mock = True
            if self._primary_provider is None and provider:
                self._primary_provider = provider
            if model:
                self._primary_model = model

            acc = self._get_or_create_attempt(reservation.attribution)
            if acc is not None:
                acc.llm_duration_ms += measured_ms
                if provider:
                    acc.provider = provider
                if model:
                    acc.model_name = model
                if provider == "mock":
                    acc.is_mock = True

            usage = response.usage
            if usage is not None:
                self._reported_prompt_tokens += usage.prompt_tokens
                self._reported_completion_tokens += usage.completion_tokens
                self._reported_total_tokens += usage.total_tokens
                prompt_for_cost = usage.prompt_tokens
                completion_for_cost = usage.completion_tokens
                if acc is not None:
                    acc.reported_prompt_tokens += usage.prompt_tokens
                    acc.reported_completion_tokens += usage.completion_tokens
                    acc.reported_total_tokens += usage.total_tokens
                    acc.has_reported_usage = True
            else:
                self._unknown_usage_responses += 1
                est_completion = max(1, len(response.content) // 4) if response.content else 0
                # Fall back to prompt reservation remainder or minimal completion estimate.
                est_prompt = max(1, reservation.reserved_tokens - (reservation.effective_max_tokens or 0))
                self._estimated_prompt_tokens += est_prompt
                self._estimated_completion_tokens += est_completion
                self._estimated_total_tokens += est_prompt + est_completion
                prompt_for_cost = None
                completion_for_cost = None
                if acc is not None:
                    acc.unknown_usage_calls += 1
                    acc.estimated_tokens += est_prompt + est_completion

            cost_est = self.pricing.estimate_llm_cost(
                provider=provider,
                model=model,
                prompt_tokens=prompt_for_cost,
                completion_tokens=completion_for_cost,
            )
            if cost_est.cost_known and cost_est.estimated_cost_usd is not None:
                self._known_cost_usd += cost_est.estimated_cost_usd
                if cost_est.is_synthetic:
                    self._has_synthetic_cost = True
                if acc is not None:
                    acc.known_cost_usd += cost_est.estimated_cost_usd
                    acc.has_known_cost = True
            else:
                self._unknown_cost_responses += 1
                if acc is not None:
                    acc.unknown_cost_calls += 1

            # Post-call reconciliation check: real provider calls cannot be undone,
            # so record real consumption first and fail if the cap was exceeded.
            if (
                self.policy.max_tokens is not None
                and self._committed_tokens() > self.policy.max_tokens
            ):
                self.note_limit_exceeded(
                    ErrorCode.TOKEN_BUDGET_EXCEEDED,
                    f"Token budget ({self.policy.max_tokens}) exceeded after provider response.",
                )
                raise BudgetExceededError(
                    f"Token budget ({self.policy.max_tokens}) exceeded.",
                    error_code=ErrorCode.TOKEN_BUDGET_EXCEEDED,
                    limit_type="max_tokens",
                    limit=self.policy.max_tokens,
                    consumed=self._committed_tokens(),
                    unit="tokens",
                )

            if (
                self.policy.max_cost_usd is not None
                and self._known_cost_usd > self.policy.max_cost_usd + _COST_EPSILON
            ):
                self.note_limit_exceeded(
                    ErrorCode.COST_BUDGET_EXCEEDED,
                    f"Cost budget (${self.policy.max_cost_usd:.6f}) exceeded after provider response.",
                )
                raise BudgetExceededError(
                    f"Estimated cost budget (${self.policy.max_cost_usd:.6f}) exceeded.",
                    error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                    limit_type="max_cost_usd",
                    limit=self.policy.max_cost_usd,
                    consumed=round(self._known_cost_usd, 8),
                    unit="USD",
                )

    def reconcile_llm_failure_sync(
        self,
        reservation: LLMReservation,
        *,
        consumption_possible: bool = True,
    ) -> None:
        """Atomically release provisional reservations without yielding under cancellation."""
        elapsed_ms = round((time.perf_counter() - reservation.started_monotonic) * 1000.0, 2)
        self._in_flight_llm_calls = max(0, self._in_flight_llm_calls - 1)
        self._reserved_tokens = max(0, self._reserved_tokens - reservation.reserved_tokens)
        self._reserved_cost_usd = max(
            0.0, self._reserved_cost_usd - reservation.reserved_cost_usd
        )
        self._llm_calls_failed += 1
        self._llm_duration_ms += elapsed_ms
        if consumption_possible:
            self._unknown_usage_failures += 1
            self._unknown_cost_failures += 1
        acc = self._get_or_create_attempt(reservation.attribution)
        if acc is not None:
            acc.llm_duration_ms += elapsed_ms
            if consumption_possible:
                acc.unknown_usage_calls += 1
                acc.unknown_cost_calls += 1

    async def reconcile_llm_failure(
        self,
        reservation: LLMReservation,
        *,
        consumption_possible: bool = True,
    ) -> None:
        """Release provisional reservations when an LLM call fails or is cancelled."""
        async with self._lock:
            self.reconcile_llm_failure_sync(
                reservation, consumption_possible=consumption_possible
            )

    def check_and_record_tool_call_sync(
        self,
        tool_name: str,
        *,
        agent_id: str | None = None,
        step_id: str | None = None,
    ) -> None:
        """Synchronously enforce max_tool_calls and max_cost_usd BEFORE counting/running a tool."""
        if (
            self.policy.max_tool_calls is not None
            and self._tool_calls_started >= self.policy.max_tool_calls
        ):
            self._tool_calls_blocked += 1
            self.note_limit_exceeded(
                ErrorCode.TOOL_CALL_LIMIT_EXCEEDED,
                f"Tool call limit ({self.policy.max_tool_calls}) reached for '{tool_name}'.",
            )
            raise BudgetExceededError(
                f"Maximum tool calls ({self.policy.max_tool_calls}) exceeded.",
                error_code=ErrorCode.TOOL_CALL_LIMIT_EXCEEDED,
                limit_type="max_tool_calls",
                limit=self.policy.max_tool_calls,
                consumed=self._tool_calls_started,
                requested=1,
                unit="calls",
            )

        cost_est = self.pricing.estimate_tool_cost(tool_name, 1)

        if self.policy.max_cost_usd is not None:
            if self.policy.strict_budget and self._unknown_cost_calls > 0:
                self._tool_calls_blocked += 1
                self.note_limit_exceeded(
                    ErrorCode.COST_BUDGET_EXCEEDED,
                    f"Cost budget blocked tool '{tool_name}' after unknown prior cost.",
                )
                raise BudgetExceededError(
                    "Cost budget cannot be verified after prior unknown cost.",
                    error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                    limit_type="max_cost_usd",
                    limit=self.policy.max_cost_usd,
                    consumed=round(self._known_cost_usd + self._reserved_cost_usd, 8),
                    unit="USD",
                    reason="unknown_prior_cost",
                )
            if not cost_est.cost_known or cost_est.estimated_cost_usd is None:
                if self.policy.strict_budget:
                    self._tool_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.COST_BUDGET_EXCEEDED,
                        f"Cost budget blocked unpriced tool '{tool_name}'.",
                    )
                    raise BudgetExceededError(
                        f"Estimated cost budget cannot be enforced without pricing for tool '{tool_name}'.",
                        error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                        limit_type="max_cost_usd",
                        limit=self.policy.max_cost_usd,
                        consumed=round(self._known_cost_usd + self._reserved_cost_usd, 8),
                        unit="USD",
                        reason="missing_tool_pricing",
                    )
            else:
                current_cost = self._known_cost_usd + self._reserved_cost_usd
                if current_cost + cost_est.estimated_cost_usd > self.policy.max_cost_usd + _COST_EPSILON:
                    self._tool_calls_blocked += 1
                    self.note_limit_exceeded(
                        ErrorCode.COST_BUDGET_EXCEEDED,
                        f"Cost budget (${self.policy.max_cost_usd:.6f}) exceeded by tool '{tool_name}'.",
                    )
                    raise BudgetExceededError(
                        f"Estimated cost budget (${self.policy.max_cost_usd:.6f}) exceeded.",
                        error_code=ErrorCode.COST_BUDGET_EXCEEDED,
                        limit_type="max_cost_usd",
                        limit=self.policy.max_cost_usd,
                        consumed=round(current_cost, 8),
                        requested=round(cost_est.estimated_cost_usd, 8),
                        unit="USD",
                    )

        # All checks passed: now record the tool call and its cost.
        self._tool_calls_started += 1
        attribution = current_attempt_attribution.get()
        if attribution is None and step_id and agent_id:
            attribution = AttemptAttribution(step_id=step_id, agent_id=agent_id, attempt=1)
        acc = self._get_or_create_attempt(attribution)
        if acc is not None:
            acc.tool_calls += 1
        if cost_est.cost_known and cost_est.estimated_cost_usd is not None:
            self._known_cost_usd += cost_est.estimated_cost_usd
            if cost_est.is_synthetic:
                self._has_synthetic_cost = True
            if acc is not None:
                acc.known_cost_usd += cost_est.estimated_cost_usd
                acc.has_known_cost = True
        else:
            # Tools without configured pricing stay marked unknown (never declared free).
            self._unknown_cost_responses += 1
            if acc is not None:
                acc.unknown_cost_calls += 1

    async def reserve_tool_call(
        self,
        tool_name: str,
        *,
        agent_id: str | None = None,
        step_id: str | None = None,
    ) -> None:
        """Async wrapper around tool call budget reservation."""
        async with self._lock:
            self.check_and_record_tool_call_sync(
                tool_name, agent_id=agent_id, step_id=step_id
            )

    def record_tool_outcome_sync(self, *, success: bool) -> None:
        if success:
            self._tool_calls_completed += 1
        else:
            self._tool_calls_failed += 1

    def finalize_attempt(
        self,
        *,
        step_id: str,
        agent_id: str,
        attempt: int,
        status: Literal["success", "failed", "cancelled"],
        duration_ms: float,
        error_code: ErrorCode | None = None,
        agent_metrics: ExecutionMetrics | None = None,
    ) -> ExecutionMetrics | None:
        """Finalize an attempt's metrics without double-counting tracked LLM calls."""
        acc = self._get_or_create_attempt(
            AttemptAttribution(step_id=step_id, agent_id=agent_id, attempt=attempt)
        )
        assert acc is not None
        acc.status = status
        acc.error_code = error_code
        acc.duration_ms = round(duration_ms, 3)

        # If the agent did not invoke BaseLLMAdapter (e.g., unit-test StubAgent),
        # ingest agent-reported metrics once without duplicating tracked calls.
        if acc.llm_calls == 0 and agent_metrics is not None:
            if agent_metrics.model_name and acc.model_name is None:
                acc.model_name = agent_metrics.model_name
                if self._primary_model is None:
                    self._primary_model = agent_metrics.model_name
            if agent_metrics.provider and acc.provider is None:
                acc.provider = agent_metrics.provider
                if self._primary_provider is None:
                    self._primary_provider = agent_metrics.provider
            if agent_metrics.llm_calls:
                acc.llm_calls += agent_metrics.llm_calls
                self._llm_calls_started += agent_metrics.llm_calls
                self._llm_calls_completed += agent_metrics.llm_calls
            if (
                agent_metrics.prompt_tokens is not None
                and agent_metrics.completion_tokens is not None
            ):
                total = (
                    agent_metrics.total_tokens
                    if agent_metrics.total_tokens is not None
                    else agent_metrics.prompt_tokens + agent_metrics.completion_tokens
                )
                acc.reported_prompt_tokens += agent_metrics.prompt_tokens
                acc.reported_completion_tokens += agent_metrics.completion_tokens
                acc.reported_total_tokens += total
                acc.has_reported_usage = True
                self._reported_prompt_tokens += agent_metrics.prompt_tokens
                self._reported_completion_tokens += agent_metrics.completion_tokens
                self._reported_total_tokens += total
                if agent_metrics.estimated_cost_usd is not None:
                    acc.known_cost_usd += agent_metrics.estimated_cost_usd
                    acc.has_known_cost = True
                    self._known_cost_usd += agent_metrics.estimated_cost_usd
                else:
                    cost_est = self.pricing.estimate_llm_cost(
                        provider=acc.provider,
                        model=acc.model_name,
                        prompt_tokens=agent_metrics.prompt_tokens,
                        completion_tokens=agent_metrics.completion_tokens,
                    )
                    if cost_est.cost_known and cost_est.estimated_cost_usd is not None:
                        acc.known_cost_usd += cost_est.estimated_cost_usd
                        acc.has_known_cost = True
                        self._known_cost_usd += cost_est.estimated_cost_usd
                        if cost_est.is_synthetic:
                            self._has_synthetic_cost = True

        preserve_none = status == "failed" and agent_metrics is None
        if preserve_none:
            return None

        attempt_cost_known = acc.has_known_cost and acc.unknown_cost_calls == 0
        prompt_tok = acc.reported_prompt_tokens if acc.has_reported_usage else None
        comp_tok = acc.reported_completion_tokens if acc.has_reported_usage else None
        tot_tok = acc.reported_total_tokens if acc.has_reported_usage else None
        return ExecutionMetrics(
            duration_ms=(
                agent_metrics.duration_ms
                if agent_metrics is not None and agent_metrics.duration_ms is not None
                else round(duration_ms, 3)
            ),
            model_name=acc.model_name,
            provider=acc.provider,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
            total_tokens=tot_tok,
            estimated_cost_usd=round(acc.known_cost_usd, 8) if attempt_cost_known else None,
            llm_calls=acc.llm_calls,
            tool_calls=acc.tool_calls,
            attempt=acc.attempt,
            is_mock=acc.is_mock,
            cost_known=attempt_cost_known,
            usage_reported=acc.has_reported_usage and acc.unknown_usage_calls == 0,
        )

    @property
    def _unknown_usage_calls(self) -> int:
        return self._unknown_usage_responses + self._unknown_usage_failures

    @property
    def _unknown_cost_calls(self) -> int:
        return self._unknown_cost_responses + self._unknown_cost_failures

    def _cost_status(
        self,
    ) -> tuple[
        bool,
        Literal["estimated", "estimated_synthetic", "partial", "unknown", "not_applicable_mock"],
    ]:
        total_billed_ops = self._llm_calls_started + self._tool_calls_started
        if total_billed_ops == 0 and self._known_cost_usd == 0.0:
            return (False, "not_applicable_mock" if self._is_mock else "unknown")
        if self._unknown_cost_calls == 0 and (self._llm_calls_completed > 0 or self._tool_calls_started > 0):
            return (True, "estimated_synthetic" if self._has_synthetic_cost else "estimated")
        if self._known_cost_usd > 0.0:
            return (False, "partial")
        if self._is_mock:
            return (False, "not_applicable_mock")
        return (False, "unknown")

    def to_run_execution_metrics(self, *, duration_ms: float | None = None) -> ExecutionMetrics:
        """Build the ExecutionMetrics payload stored on terminal RunCompleted/RunFailed events."""
        cost_known, _ = self._cost_status()
        has_reported = self._reported_total_tokens > 0 or (
            self._llm_calls_completed > 0 and self._unknown_usage_calls == 0
        )
        return ExecutionMetrics(
            duration_ms=round(duration_ms, 3) if duration_ms is not None else round(self.elapsed_seconds() * 1000.0, 3),
            model_name=self._primary_model,
            provider=self._primary_provider,
            prompt_tokens=self._reported_prompt_tokens if has_reported else None,
            completion_tokens=self._reported_completion_tokens if has_reported else None,
            total_tokens=self._reported_total_tokens if has_reported else None,
            estimated_cost_usd=round(self._known_cost_usd, 8) if cost_known else None,
            llm_calls=self._llm_calls_started,
            tool_calls=self._tool_calls_started,
            is_mock=self._is_mock,
            cost_known=cost_known,
            usage_reported=self._unknown_usage_calls == 0,
        )

    def build_summary(
        self,
        *,
        status: RunStatus,
        error_code: ErrorCode | None = None,
        termination_reason: str | None = None,
        duration_ms: float | None = None,
    ) -> RunExecutionSummary:
        """Build the complete, non-double-counted run summary snapshot."""
        cost_known, cost_status = self._cost_status()
        wall_ms = (
            round(duration_ms, 3)
            if duration_ms is not None
            else round(self.elapsed_seconds() * 1000.0, 3)
        )

        attempt_records: list[AttemptMetricRecord] = []
        by_step: dict[str, AggregateMetricBreakdown] = {}
        by_agent: dict[str, AggregateMetricBreakdown] = {}
        agent_duration_ms = 0.0

        for key in self._attempt_order:
            acc = self._attempts[key]
            acc_cost_known = acc.has_known_cost and acc.unknown_cost_calls == 0
            acc_dur = acc.duration_ms or 0.0
            agent_duration_ms += acc_dur

            record = AttemptMetricRecord(
                run_id=self.run_id,
                service=self.service,
                plan_id=self.plan_id,
                agent_id=acc.agent_id,
                step_id=acc.step_id,
                attempt=acc.attempt,
                status=acc.status,
                error_code=acc.error_code,
                provider=acc.provider,
                model_name=acc.model_name,
                duration_ms=acc.duration_ms,
                llm_duration_ms=round(acc.llm_duration_ms, 3),
                prompt_tokens=acc.reported_prompt_tokens if acc.has_reported_usage else None,
                completion_tokens=acc.reported_completion_tokens if acc.has_reported_usage else None,
                total_tokens=acc.reported_total_tokens if acc.has_reported_usage else None,
                estimated_tokens=acc.estimated_tokens,
                unknown_usage_calls=acc.unknown_usage_calls,
                llm_calls=acc.llm_calls,
                tool_calls=acc.tool_calls,
                estimated_cost_usd=round(acc.known_cost_usd, 8) if acc_cost_known else None,
                cost_known=acc_cost_known,
                is_mock=acc.is_mock,
            )
            attempt_records.append(record)

            for mapping, group_key in ((by_step, acc.step_id), (by_agent, acc.agent_id)):
                existing = mapping.get(group_key)
                if existing is None:
                    mapping[group_key] = AggregateMetricBreakdown(
                        duration_ms=round(acc_dur, 3),
                        llm_duration_ms=round(acc.llm_duration_ms, 3),
                        attempts=1,
                        llm_calls=acc.llm_calls,
                        tool_calls=acc.tool_calls,
                        prompt_tokens=acc.reported_prompt_tokens,
                        completion_tokens=acc.reported_completion_tokens,
                        total_tokens=acc.reported_total_tokens + acc.estimated_tokens,
                        estimated_tokens=acc.estimated_tokens,
                        estimated_cost_usd=round(acc.known_cost_usd, 8) if acc_cost_known else None,
                        cost_known=acc_cost_known,
                        unknown_usage_calls=acc.unknown_usage_calls,
                    )
                else:
                    merged_cost_known = existing.cost_known and acc_cost_known
                    merged_cost = (
                        round((existing.estimated_cost_usd or 0.0) + acc.known_cost_usd, 8)
                        if merged_cost_known
                        else None
                    )
                    mapping[group_key] = AggregateMetricBreakdown(
                        duration_ms=round(existing.duration_ms + acc_dur, 3),
                        llm_duration_ms=round(existing.llm_duration_ms + acc.llm_duration_ms, 3),
                        attempts=existing.attempts + 1,
                        llm_calls=existing.llm_calls + acc.llm_calls,
                        tool_calls=existing.tool_calls + acc.tool_calls,
                        prompt_tokens=existing.prompt_tokens + acc.reported_prompt_tokens,
                        completion_tokens=existing.completion_tokens + acc.reported_completion_tokens,
                        total_tokens=existing.total_tokens + acc.reported_total_tokens + acc.estimated_tokens,
                        estimated_tokens=existing.estimated_tokens + acc.estimated_tokens,
                        estimated_cost_usd=merged_cost,
                        cost_known=merged_cost_known,
                        unknown_usage_calls=existing.unknown_usage_calls + acc.unknown_usage_calls,
                    )

        total_tokens = self._committed_tokens()
        remaining_llm = (
            max(0, self.policy.max_llm_calls - self._llm_calls_started)
            if self.policy.max_llm_calls is not None
            else None
        )
        remaining_tokens = (
            max(0, self.policy.max_tokens - self._effective_tokens_committed_and_reserved())
            if self.policy.max_tokens is not None
            else None
        )
        remaining_cost = (
            max(0.0, round(self.policy.max_cost_usd - (self._known_cost_usd + self._reserved_cost_usd), 8))
            if self.policy.max_cost_usd is not None
            else None
        )
        remaining_tools = (
            max(0, self.policy.max_tool_calls - self._tool_calls_started)
            if self.policy.max_tool_calls is not None
            else None
        )

        budget = BudgetSnapshot(
            max_llm_calls=self.policy.max_llm_calls,
            remaining_llm_calls=remaining_llm,
            max_tokens=self.policy.max_tokens,
            remaining_tokens=remaining_tokens,
            max_cost_usd=self.policy.max_cost_usd,
            remaining_cost_usd=remaining_cost,
            max_tool_calls=self.policy.max_tool_calls,
            remaining_tool_calls=remaining_tools,
            run_timeout_seconds=self.policy.run_timeout_seconds,
            remaining_run_seconds=self.remaining_run_seconds(),
            in_flight_llm_calls=self._in_flight_llm_calls,
            reserved_tokens=self._reserved_tokens,
            reserved_cost_usd=round(self._reserved_cost_usd, 8),
            llm_calls_blocked=self._llm_calls_blocked,
            tool_calls_blocked=self._tool_calls_blocked,
        )

        limit_exceeded = self._limit_exceeded
        if limit_exceeded is None and error_code in {
            ErrorCode.GLOBAL_TIMEOUT_ERROR,
            ErrorCode.TIMEOUT_ERROR,
            ErrorCode.LLM_CALL_LIMIT_EXCEEDED,
            ErrorCode.TOKEN_BUDGET_EXCEEDED,
            ErrorCode.COST_BUDGET_EXCEEDED,
            ErrorCode.TOOL_CALL_LIMIT_EXCEEDED,
        }:
            limit_exceeded = error_code.value

        return RunExecutionSummary(
            run_id=self.run_id,
            service=self.service,
            plan_id=self.plan_id,
            status=status,
            error_code=error_code,
            termination_reason=termination_reason or self._termination_reason,
            limit_exceeded=limit_exceeded,
            duration_ms=wall_ms,
            agent_duration_ms=round(agent_duration_ms, 3),
            llm_duration_ms=round(self._llm_duration_ms, 3),
            retry_wait_ms=round(self._retry_wait_ms, 3),
            llm_calls=self._llm_calls_started,
            llm_calls_completed=self._llm_calls_completed,
            llm_calls_failed=self._llm_calls_failed,
            llm_calls_blocked=self._llm_calls_blocked,
            tool_calls=self._tool_calls_started,
            tool_calls_completed=self._tool_calls_completed,
            tool_calls_failed=self._tool_calls_failed,
            tool_calls_blocked=self._tool_calls_blocked,
            reported_prompt_tokens=self._reported_prompt_tokens,
            reported_completion_tokens=self._reported_completion_tokens,
            reported_total_tokens=self._reported_total_tokens,
            estimated_prompt_tokens=self._estimated_prompt_tokens,
            estimated_completion_tokens=self._estimated_completion_tokens,
            estimated_total_tokens=self._estimated_total_tokens,
            total_tokens=total_tokens,
            unknown_usage_calls=self._unknown_usage_calls,
            usage_reported=self._unknown_usage_calls == 0,
            estimated_cost_usd=round(self._known_cost_usd, 8) if cost_known else None,
            known_partial_cost_usd=(
                round(self._known_cost_usd, 8) if self._known_cost_usd > 0 and not cost_known else None
            ),
            cost_known=cost_known,
            cost_status=cost_status,
            is_mock=self._is_mock,
            budget=budget,
            by_agent=by_agent,
            by_step=by_step,
            attempts=attempt_records,
        )
