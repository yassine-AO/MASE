"""Unified async LLM adapter interface, mock double, and OpenAI-compatible client."""

from abc import ABC, abstractmethod
from collections.abc import Callable
from contextvars import ContextVar
import functools
import json
import os
import time
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator

from backend.schemas.enums import ErrorCode, NonEmptyStr

SchemaT = TypeVar("SchemaT", bound=BaseModel)
_in_tracked_llm_call: ContextVar[bool] = ContextVar("mase_in_tracked_llm_call", default=False)


class LLMAdapterError(Exception):
    """Sanitized error raised when an LLM provider call or structured parse fails."""

    def __init__(
        self,
        message: str,
        *,
        error_code: ErrorCode = ErrorCode.LLM_PROVIDER_ERROR,
        retryable: bool = False,
        details: dict[str, JsonValue] | None = None,
        consumption_possible: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable
        self.details = details
        if consumption_possible is None:
            self.consumption_possible = error_code != ErrorCode.RATE_LIMIT_ERROR
        else:
            self.consumption_possible = consumption_possible


class LLMMessage(BaseModel):
    """Single chat message sent to an LLM provider."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: NonEmptyStr


class LLMRequest(BaseModel):
    """Provider-agnostic request payload for text or structured generation."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    messages: list[LLMMessage] = Field(min_length=1)
    model: NonEmptyStr | None = None
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    json_mode: bool = False
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class LLMUsage(BaseModel):
    """Token consumption reported by an LLM provider."""

    model_config = ConfigDict(extra="forbid")

    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_total_tokens(self) -> "LLMUsage":
        """Ensure total_tokens equals prompt_tokens + completion_tokens."""
        expected = self.prompt_tokens + self.completion_tokens
        if self.total_tokens != expected:
            raise ValueError(
                f"total_tokens ({self.total_tokens}) must equal "
                f"prompt_tokens + completion_tokens ({expected})."
            )
        return self


class LLMResponse(BaseModel):
    """Provider-agnostic response returned by BaseLLMAdapter.generate."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    content: str
    model: NonEmptyStr
    provider: NonEmptyStr | None = None
    usage: LLMUsage | None = None
    latency_ms: float | None = Field(default=None, ge=0.0)


def _strip_json_fences(raw_text: str) -> str:
    """Remove optional markdown code fences around a JSON payload."""
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class BaseLLMAdapter(ABC):
    """Abstract interface for all LLM provider adapters."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        orig_generate = cls.__dict__.get("generate")
        if orig_generate is None or getattr(orig_generate, "_mase_budget_wrapped", False):
            return

        @functools.wraps(orig_generate)
        async def _tracked_generate(self: BaseLLMAdapter, request: LLMRequest) -> LLMResponse:
            if _in_tracked_llm_call.get():
                return await orig_generate(self, request)
            from backend.core.orchestrator.budget import current_run_tracker

            tracker = current_run_tracker.get()
            if tracker is None:
                return await orig_generate(self, request)

            provider = getattr(self, "_provider", None) or getattr(self, "provider", None)
            if provider is None and isinstance(self, MockLLMAdapter):
                provider = "mock"
            model = (
                request.model
                or getattr(self, "_model", None)
                or getattr(self, "_default_model", None)
                or getattr(self, "model", None)
            )
            reservation = await tracker.reserve_llm_call(
                request, provider=provider, model=model
            )
            effective_request = (
                request.model_copy(update={"max_tokens": reservation.effective_max_tokens})
                if reservation.effective_max_tokens != request.max_tokens
                else request
            )
            token = _in_tracked_llm_call.set(True)
            try:
                response = await orig_generate(self, effective_request)
            except BaseException as exc:
                consumption_possible = getattr(exc, "consumption_possible", True)
                tracker.reconcile_llm_failure_sync(
                    reservation, consumption_possible=bool(consumption_possible)
                )
                raise
            finally:
                _in_tracked_llm_call.reset(token)
            await tracker.reconcile_llm_success(reservation, response)
            return response

        _tracked_generate._mase_budget_wrapped = True  # type: ignore[attr-defined]
        setattr(cls, "generate", _tracked_generate)

    @abstractmethod
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Execute an async LLM completion and return a normalized response."""

    async def generate_structured(
        self, request: LLMRequest, schema: type[SchemaT]
    ) -> tuple[SchemaT, LLMResponse]:
        """Request JSON output and validate it against a Pydantic V2 model."""
        json_request = (
            request if request.json_mode else request.model_copy(update={"json_mode": True})
        )
        response = await self.generate(json_request)
        cleaned = _strip_json_fences(response.content)
        try:
            parsed = json.loads(cleaned)
            validated = schema.model_validate(parsed)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise LLMAdapterError(
                "LLM returned invalid structured output.",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=True,
            ) from exc
        return validated, response


def _extract_topic(user_prompt: str) -> str:
    """Extract the core user topic from a single-line or multi-section prompt."""
    lines = [line.strip() for line in user_prompt.strip().splitlines() if line.strip()]
    for index, line in enumerate(lines):
        if line == "Original request:" and index + 1 < len(lines):
            return lines[index + 1][:120]
    if lines and lines[0].startswith("Generate diverse, practical ideas for this request:"):
        return lines[1][:120] if len(lines) > 1 else "General topic"
    return (lines[-1][:120] if lines else "") or "General topic"


def _default_mock_brainstorm_payload(role: str, user_prompt: str) -> dict[str, Any]:
    """Build deterministic structured JSON payloads for offline Brainstorm runs."""
    topic = _extract_topic(user_prompt)
    if role == "brainstorm.generator":
        return {
            "topic": topic,
            "ideas": [
                {
                    "id": "idea-1",
                    "title": f"Pilot Program for {topic}",
                    "description": f"Launch a focused small-scale pilot addressing: {topic}.",
                    "target_users": ["Early adopters", "Core stakeholders"],
                    "value_proposition": "Fast validation with low upfront commitment.",
                },
                {
                    "id": "idea-2",
                    "title": f"Self-Service Platform for {topic}",
                    "description": f"Provide automated workflows and analytics tailored to: {topic}.",
                    "target_users": ["Operations teams", "End users"],
                    "value_proposition": "Scales across users with minimal manual overhead.",
                },
            ],
            "assumptions": [
                "Initial users are reachable through existing channels.",
                "Core scope can be tested within a 4-week iteration.",
            ],
        }
    if role == "brainstorm.critic":
        return {
            "critiques": [
                {
                    "idea_id": "idea-1",
                    "strengths": ["Low initial cost", "Quick feedback loop"],
                    "weaknesses": ["Limited initial reach"],
                    "risks": ["Low early adoption without clear incentives"],
                    "contradictions": [],
                    "severity": "medium",
                },
                {
                    "idea_id": "idea-2",
                    "strengths": ["High scalability"],
                    "weaknesses": ["Higher upfront engineering effort"],
                    "risks": ["Scope creep before validating user demand"],
                    "contradictions": ["Automation assumes stable requirements early on"],
                    "severity": "high",
                },
            ],
            "overall_concerns": [
                "Validate user demand before committing to full platform automation."
            ],
        }
    if role == "brainstorm.feasibility":
        return {
            "assessments": [
                {
                    "idea_id": "idea-1",
                    "technical_feasibility": "high",
                    "resource_requirements": ["1-2 engineers", "4-week pilot window"],
                    "constraints": ["Requires clear success metrics"],
                    "mitigations": ["Define adoption KPIs before launch"],
                    "recommended_next_step": "Run a 2-week prototype with 10-20 users.",
                },
                {
                    "idea_id": "idea-2",
                    "technical_feasibility": "medium",
                    "resource_requirements": ["Backend API", "Frontend dashboard", "Monitoring"],
                    "constraints": ["Longer delivery timeline and maintenance cost"],
                    "mitigations": ["Stage rollout after pilot validation"],
                    "recommended_next_step": "Defer full build until pilot metrics are met.",
                },
            ],
            "key_constraints": ["Budget and timeline favor phased delivery."],
        }
    if role == "brainstorm.router":
        return {"level": "standard"}
    if role in {"brainstorm.synthesizer", "brainstorm.direct"}:
        return {
            "summary": f"Structured synthesis for: {topic}. Prioritize a phased pilot before scaling.",
            "recommended_ideas": [
                {
                    "idea_id": "idea-1",
                    "title": f"Pilot Program for {topic}",
                    "description": f"Start with a focused pilot addressing: {topic}.",
                    "key_risks": ["Low early adoption without clear incentives"],
                    "feasibility_notes": ["High technical feasibility within 4 weeks"],
                    "action_plan": [
                        "Define measurable pilot success criteria",
                        "Recruit initial cohort and collect feedback",
                    ],
                    "priority_rank": 1,
                },
                {
                    "idea_id": "idea-2",
                    "title": f"Self-Service Platform for {topic}",
                    "description": f"Expand into an automated platform for: {topic}.",
                    "key_risks": ["Scope creep before validating user demand"],
                    "feasibility_notes": ["Medium feasibility; best sequenced after pilot"],
                    "action_plan": [
                        "Reuse pilot learnings to lock core requirements",
                        "Deliver MVP automation incrementally",
                    ],
                    "priority_rank": 2,
                },
            ],
            "next_steps": [
                "Approve pilot scope and KPIs",
                "Run initial user validation sprint",
            ],
            "confidence_notes": "High confidence in phased approach; monitor early adoption.",
        }
    return {"content": f"Mock response for {role or 'default'}: {topic}"}


MockHandler = str | dict[str, Any] | Callable[[LLMRequest], str | dict[str, Any]]


class MockLLMAdapter(BaseLLMAdapter):
    """Deterministic offline LLM adapter for unit tests, integration tests, and demos."""

    def __init__(
        self,
        *,
        responses: dict[str, MockHandler] | None = None,
        errors: dict[str, Exception] | None = None,
        default_model: str = "mock-llm-v1",
        latency_ms: float = 5.0,
    ) -> None:
        self._responses = dict(responses) if responses is not None else {}
        self._errors = dict(errors) if errors is not None else {}
        self._default_model = default_model
        self._latency_ms = latency_ms
        self.calls: list[LLMRequest] = []

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Return a deterministic response or raise a configured test error."""
        self.calls.append(request)
        role = str(request.metadata.get("agent_id", ""))
        if role in self._errors:
            raise self._errors[role]

        user_prompt = next(
            (msg.content for msg in reversed(request.messages) if msg.role == "user"),
            request.messages[-1].content,
        )

        if role in self._responses:
            handler = self._responses[role]
            raw = handler(request) if callable(handler) else handler
        else:
            raw = _default_mock_brainstorm_payload(role, user_prompt)

        content = raw if isinstance(raw, str) else json.dumps(raw)
        prompt_tokens = sum(max(1, len(m.content) // 4) for m in request.messages)
        completion_tokens = max(1, len(content) // 4)
        return LLMResponse(
            content=content,
            model=request.model or self._default_model,
            provider="mock",
            usage=LLMUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            latency_ms=self._latency_ms,
        )


class OpenAICompatibleLLMAdapter(BaseLLMAdapter):
    """Async HTTP adapter for OpenAI-compatible Chat Completions endpoints."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        provider: str | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("api_key must be a non-empty string.")
        self._api_key = api_key.strip()
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        if provider is not None:
            self._provider = provider
        elif "groq.com" in self._base_url:
            self._provider = "groq"
        elif "openai.com" in self._base_url:
            self._provider = "openai"
        else:
            self._provider = "openai_compatible"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Send a chat completion request using httpx.AsyncClient."""
        model = request.model or self._model
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        endpoint = f"{self._base_url}/chat/completions"
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(endpoint, json=payload, headers=headers)
        except httpx.ConnectTimeout as exc:
            raise LLMAdapterError(
                "LLM provider connection timed out before dispatch.",
                error_code=ErrorCode.TIMEOUT_ERROR,
                retryable=True,
                consumption_possible=False,
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMAdapterError(
                "LLM provider request timed out.",
                error_code=ErrorCode.TIMEOUT_ERROR,
                retryable=True,
                consumption_possible=True,
            ) from exc
        except httpx.ConnectError as exc:
            raise LLMAdapterError(
                "LLM provider connection failed before dispatch.",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=True,
                consumption_possible=False,
            ) from exc
        except httpx.RequestError as exc:
            raise LLMAdapterError(
                "LLM provider network request failed.",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=True,
                consumption_possible=True,
            ) from exc

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        if response.status_code == 429:
            delay = response.headers.get("retry-after", "").strip()
            details = ({"retry_after_seconds": int(delay)}
                       if delay.isascii() and delay.isdigit() and len(delay) <= 8 else None)
            raise LLMAdapterError(
                "LLM provider rate limit exceeded.",
                details=details,
                error_code=ErrorCode.RATE_LIMIT_ERROR,
                retryable=True,
                consumption_possible=False,
            )
        if response.status_code >= 500:
            raise LLMAdapterError(
                f"LLM provider server error (HTTP {response.status_code}).",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=True,
                consumption_possible=True,
            )
        if response.status_code >= 400:
            raise LLMAdapterError(
                f"LLM provider rejected request (HTTP {response.status_code}).",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=False,
                consumption_possible=False,
            )

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("Expected string content in provider response.")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMAdapterError(
                "Unexpected response structure from LLM provider.",
                error_code=ErrorCode.LLM_PROVIDER_ERROR,
                retryable=True,
            ) from exc

        usage_obj = data.get("usage")
        usage: LLMUsage | None = None
        if isinstance(usage_obj, dict):
            prompt_tokens = usage_obj.get("prompt_tokens")
            completion_tokens = usage_obj.get("completion_tokens")
            total_tokens = usage_obj.get("total_tokens")
            if (
                isinstance(prompt_tokens, int)
                and isinstance(completion_tokens, int)
                and isinstance(total_tokens, int)
            ):
                usage = LLMUsage(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                )

        return LLMResponse(
            content=content,
            model=str(data.get("model") or model),
            provider=self._provider,
            usage=usage,
            latency_ms=latency_ms,
        )


GROQ_DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DEFAULT_MODEL = "openai/gpt-oss-20b"


def create_llm_adapter(
    *,
    provider: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
) -> BaseLLMAdapter:
    """Create an LLM adapter from explicit arguments or environment variables."""
    resolved_provider = (provider or os.getenv("LLM_PROVIDER", "mock")).strip().lower()
    if resolved_provider == "mock":
        return MockLLMAdapter(default_model=model or os.getenv("LLM_MODEL", "mock-llm-v1"))
    if resolved_provider == "groq":
        resolved_key = api_key or os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY", "")
        return OpenAICompatibleLLMAdapter(
            api_key=resolved_key,
            model=model or os.getenv("LLM_MODEL", GROQ_DEFAULT_MODEL),
            base_url=base_url or os.getenv("LLM_BASE_URL", GROQ_DEFAULT_BASE_URL),
            provider="groq",
        )
    if resolved_provider in {"openai", "openai_compatible"}:
        resolved_key = api_key or os.getenv("LLM_API_KEY", "")
        if resolved_key.strip().startswith("gsk_") and not (base_url or os.getenv("LLM_BASE_URL")):
            return OpenAICompatibleLLMAdapter(
                api_key=resolved_key,
                model=model or os.getenv("LLM_MODEL", GROQ_DEFAULT_MODEL),
                base_url=GROQ_DEFAULT_BASE_URL,
                provider="groq",
            )
        return OpenAICompatibleLLMAdapter(
            api_key=resolved_key,
            model=model or os.getenv("LLM_MODEL", "gpt-4o-mini"),
            base_url=base_url or os.getenv("LLM_BASE_URL", "https://api.openai.com/v1"),
            provider=resolved_provider,
        )
    raise ValueError(f"Unsupported LLM provider: {resolved_provider}")
