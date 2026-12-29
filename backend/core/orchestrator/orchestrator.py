"""Execute a validated plan with isolated state, budgets, timeouts, and typed messages."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
import time

from backend.core.memory import RunMemory
from backend.core.message_bus import EventStream, MessageBus
from backend.core.orchestrator.agent_resolver import AgentResolver
from backend.core.orchestrator.budget import (
    AttemptAttribution,
    BudgetExceededError,
    RunBudgetTracker,
    current_attempt_attribution,
    current_run_tracker,
)
from backend.core.orchestrator.execution_policy import ExecutionPolicy
from backend.core.orchestrator.pricing import PricingCatalog
from backend.core.orchestrator.scheduler import DependencyScheduler
from backend.core.registry import RegistryError
from backend.schemas import events
from backend.schemas.agent import AgentContext, AgentResult, ExecutionMetrics
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, MessageType, RunStatus
from backend.schemas.errors import ErrorResponse
from backend.schemas.message import Message
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.run import RunState

_BUDGET_ERROR_CODES = frozenset({
    ErrorCode.GLOBAL_TIMEOUT_ERROR,
    ErrorCode.LLM_CALL_LIMIT_EXCEEDED,
    ErrorCode.TOKEN_BUDGET_EXCEEDED,
    ErrorCode.COST_BUDGET_EXCEEDED,
    ErrorCode.TOOL_CALL_LIMIT_EXCEEDED,
})


PlanSelector = Callable[[str, ExecutionPolicy], Awaitable[tuple[ExecutionPlan, events.RoutingDecision]]]


class Orchestrator:
    """Reuse the resolver across runs. Pass a fresh stream to observe a run."""

    def __init__(
        self,
        resolver: AgentResolver,
        *,
        policy: ExecutionPolicy | None = None,
        pricing: PricingCatalog | None = None,
    ) -> None:
        self._policy = policy if policy is not None else ExecutionPolicy()
        self._pricing = pricing
        self._resolver = resolver

    async def execute(
        self,
        run_state: RunState,
        plan: ExecutionPlan,
        *,
        stream: EventStream | None = None,
        policy: ExecutionPolicy | None = None,
        pricing: PricingCatalog | None = None,
        select_plan: PlanSelector | None = None,
    ) -> RunState:
        """Return a terminal snapshot without modifying the caller's pending state."""
        if stream is None:
            stream = EventStream(run_state.run_id)
        elif stream.run_id != run_state.run_id or stream.history():
            raise ValueError("Expected an empty event stream for this run.")
        effective_policy = policy if policy is not None else self._policy
        effective_pricing = pricing if pricing is not None else self._pricing
        tracker = RunBudgetTracker(
            run_id=run_state.run_id, service=run_state.service, plan_id=plan.plan_id,
            policy=effective_policy, pricing=effective_pricing,
        )
        routing = None
        if select_plan is not None:
            # Charge classification and execution to the same run, including elapsed time.
            token = current_run_tracker.set(tracker)
            try:
                plan, routing = await select_plan(run_state.user_input, effective_policy)
            finally:
                current_run_tracker.reset(token)
            tracker.plan_id = plan.plan_id
            run_state = run_state.model_copy(update={"plan_id": plan.plan_id})
        execution = _Execution(
            self._resolver,
            run_state,
            plan,
            stream,
            effective_policy,
            tracker,
            routing,
        )
        return await execution.run()


class _Execution:
    """Own all mutable resources for one invocation."""

    def __init__(
        self,
        resolver: AgentResolver,
        state: RunState,
        plan: ExecutionPlan,
        stream: EventStream,
        policy: ExecutionPolicy,
        tracker: RunBudgetTracker,
        routing: events.RoutingDecision | None,
    ) -> None:
        self.policy = policy
        self.resolver = resolver
        self.service = state.service
        self.scheduler = DependencyScheduler(plan)
        self.memory = RunMemory(state, plan)
        self.stream = stream
        self.agents = {step.step_id: step.agent_id for step in plan.steps}
        self.bus = MessageBus(stream, self.agents.values())
        self.tracker = tracker
        self.routing = routing

    def _duration_ms(self, state: RunState) -> float | None:
        # Hybrid inference happens before run.started and belongs in the total.
        return self.tracker.elapsed_seconds() * 1000 if self.routing else _wall_duration_ms(state)

    async def run(self) -> RunState:
        state = self.memory.snapshot()
        self.stream.publish(events.RunCreatedPayload(
            service=state.service, user_input=state.user_input
        ))
        self.stream.publish(events.PlanSelectedPayload(
            plan_id=state.plan_id, service=state.service, step_count=len(self.agents), routing=self.routing
        ))
        self.memory.start()
        self.stream.publish(events.RunStartedPayload(plan_id=state.plan_id))

        tracker_token = current_run_tracker.set(self.tracker)
        deadline_cm = (
            asyncio.timeout(self.tracker.remaining_run_seconds())
            if self.policy.run_timeout_seconds is not None
            else nullcontext()
        )
        try:
            try:
                async with deadline_cm:
                    if self.tracker.remaining_run_seconds() == 0:
                        raise TimeoutError
                    error = await self._schedule()
            except TimeoutError:
                self.tracker.note_limit_exceeded(
                    ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    f"Run exceeded global timeout ({self.policy.run_timeout_seconds}s).",
                )
                error = ErrorResponse(
                    error_code=ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    message="Run exceeded global execution timeout.",
                    run_id=state.run_id,
                    retryable=False,
                    details={
                        "limit_type": "run_timeout_seconds",
                        "limit": self.policy.run_timeout_seconds,
                        "consumed": round(self.tracker.elapsed_seconds(), 4),
                        "unit": "seconds",
                    },
                )
            except asyncio.CancelledError:
                self.memory.cancel()
                snap = self.memory.snapshot()
                wall_ms = self._duration_ms(snap)
                summary = self.tracker.build_summary(
                    status=RunStatus.CANCELLED,
                    termination_reason="Run cancelled.",
                    duration_ms=wall_ms,
                )
                self.stream.publish(events.RunCancelledPayload())
                self.stream.attach_summary(summary)
                raise

            if error is not None:
                self.memory.fail(error)
                snap = self.memory.snapshot()
                wall_ms = self._duration_ms(snap)
                run_metrics = self.tracker.to_run_execution_metrics(duration_ms=wall_ms)
                summary = self.tracker.build_summary(
                    status=RunStatus.FAILED,
                    error_code=error.error_code,
                    termination_reason=error.message,
                    duration_ms=wall_ms,
                )
                self.stream.publish(events.RunFailedPayload(error=error, metrics=run_metrics))
                self.stream.attach_summary(summary)
                return snap

            self.memory.complete()
            result = self.memory.snapshot()
            wall_ms = self._duration_ms(result)
            run_metrics = self.tracker.to_run_execution_metrics(duration_ms=wall_ms)
            summary = self.tracker.build_summary(
                status=RunStatus.COMPLETED,
                termination_reason="Completed normally.",
                duration_ms=wall_ms,
            )
            self.stream.publish(
                events.RunCompletedPayload(final_result=result.final_result, metrics=run_metrics)
            )
            self.stream.attach_summary(summary)
            return result
        finally:
            current_run_tracker.reset(tracker_token)

    async def _schedule(self) -> ErrorResponse | None:
        active: dict[asyncio.Task[ErrorResponse | None], str] = {}
        try:
            while not self.scheduler.is_complete:
                for step in self.scheduler.claim_ready():
                    task = asyncio.create_task(self._execute_step(step), name=step.step_id)
                    active[task] = step.step_id
                done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                for task in sorted(done, key=active.__getitem__):
                    step_id = active.pop(task)
                    error = task.result()
                    if error is not None:
                        return error
                    self.scheduler.mark_succeeded(step_id)
            return None
        finally:
            for task in active:
                task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)

    async def _context(self, step: ExecutionStep) -> AgentContext:
        context = self.memory.context_for(step.step_id)
        # Direct edges use the bus. Indirect ancestors stay available via memory.
        # Each send immediately fills its inbox, so receive does not suspend even
        # when parallel steps share the same executable agent.
        for dep in step.depends_on:
            self.bus.send(Message(
                run_id=context.run_id,
                sender=self.agents[dep],
                recipient=step.agent_id,
                message_type=MessageType.TASK_RESULT,
                payload={"step_id": dep, "output": context.previous_outputs[dep]},
            ))
            delivered = await self.bus.receive(step.agent_id)
            context.previous_outputs[dep] = delivered.payload["output"]
        return context

    async def _execute_step(self, step: ExecutionStep) -> ErrorResponse | None:
        context = await self._context(step)
        # Keep one scheduler claim and one set of messages across all attempts.
        attempt = 1
        while True:
            remaining = self.tracker.remaining_run_seconds()
            if remaining is not None and remaining <= 0.0:
                self.tracker.note_limit_exceeded(
                    ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    "Global run timeout exhausted before starting step attempt.",
                )
                return ErrorResponse(
                    error_code=ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    message="Run exceeded global execution timeout.",
                    run_id=context.run_id,
                    step_id=step.step_id,
                    agent_id=step.agent_id,
                    retryable=False,
                    details={
                        "attempt": attempt,
                        "max_attempts": self.policy.max_retries + 1,
                        "limit_type": "run_timeout_seconds",
                        "limit": self.policy.run_timeout_seconds,
                    },
                )

            self.stream.publish(events.AgentStartedPayload(
                agent_id=step.agent_id, step_id=step.step_id
            ))
            outcome, attempt_metrics = await self._attempt(step, context, attempt)
            # An agent may translate a cancellation into a provider exception.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise asyncio.CancelledError
            if isinstance(outcome, AgentResult):
                self.memory.record_success(context, outcome)
                self.stream.publish(events.AgentCompletedPayload(
                    agent_id=step.agent_id, step_id=step.step_id,
                    output=outcome.output, metrics=attempt_metrics,
                ))
                return None

            self.stream.publish(events.AgentFailedPayload(
                agent_id=step.agent_id, step_id=step.step_id,
                error=outcome, metrics=attempt_metrics,
            ))
            if not outcome.retryable or attempt > self.policy.max_retries:
                return outcome

            delay = max(self.policy.retry_delay_seconds, (outcome.details or {}).get("retry_after_seconds", 0))
            remaining_after_fail = self.tracker.remaining_run_seconds()
            if remaining_after_fail is not None and (
                remaining_after_fail <= 0.0
                or delay >= remaining_after_fail
            ):
                self.tracker.note_limit_exceeded(
                    ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    "Global run timeout prevented retry.",
                )
                return ErrorResponse(
                    error_code=ErrorCode.GLOBAL_TIMEOUT_ERROR,
                    message="Retry prevented because global run timeout was exhausted.",
                    run_id=context.run_id,
                    step_id=step.step_id,
                    agent_id=step.agent_id,
                    retryable=False,
                    details={
                        "attempt": attempt,
                        "max_attempts": self.policy.max_retries + 1,
                        "limit_type": "run_timeout_seconds",
                        "limit": self.policy.run_timeout_seconds,
                        "remaining_seconds": round(remaining_after_fail, 4),
                    },
                )

            attempt += 1
            await asyncio.sleep(delay)
            self.tracker.record_retry_wait(delay)

    async def _attempt(
        self, step: ExecutionStep, context: AgentContext, attempt: int
    ) -> tuple[AgentResult | ErrorResponse, ExecutionMetrics | None]:
        code = ErrorCode.AGENT_EXECUTION_FAILED
        retryable = False
        custom_message: str | None = None
        custom_details: dict[str, object] | None = None
        raw_metrics: ExecutionMetrics | None = None

        self.tracker.start_attempt(step.step_id, step.agent_id, attempt)
        attempt_token = current_attempt_attribution.set(
            AttemptAttribution(step_id=step.step_id, agent_id=step.agent_id, attempt=attempt)
        )
        started_monotonic = time.perf_counter()
        cancelled = False

        try:
            agent = self.resolver.resolve(step.agent_id)
            if agent.definition.service != self.service:
                raise ValueError("Agent service mismatch.")
            async with asyncio.timeout(self.policy.timeout_seconds) as deadline:
                raw = await agent.execute(context.model_copy(deep=True))
            # Reject late results even when an agent suppresses cancellation.
            if deadline.expired():
                raise TimeoutError
            if not isinstance(raw, AgentResult):
                raise TypeError("Expected an agent result.")
            result = AgentResult.model_validate(raw.model_dump(warnings=False))
            if result.agent_id != step.agent_id or result.step_id != step.step_id:
                raise ValueError("Agent returned a mismatched result.")
            raw_metrics = result.metrics
            if result.status == AgentExecutionStatus.SUCCESS:
                duration_ms = (time.perf_counter() - started_monotonic) * 1000.0
                final_metrics = self.tracker.finalize_attempt(
                    step_id=step.step_id,
                    agent_id=step.agent_id,
                    attempt=attempt,
                    status="success",
                    duration_ms=duration_ms,
                    agent_metrics=raw_metrics,
                )
                return result, final_metrics
            if result.error is not None:
                error = result.error
                if (error.run_id not in (None, context.run_id)
                        or error.step_id not in (None, step.step_id)
                        or error.agent_id not in (None, step.agent_id)):
                    raise ValueError("Mismatched error identifiers.")
                code = error.error_code
                retryable = error.retryable
                if code == ErrorCode.RATE_LIMIT_ERROR and error.details:
                    retry_after = error.details.get("retry_after_seconds")
                    if type(retry_after) is int and 0 <= retry_after <= 99_999_999:
                        custom_details = {"retry_after_seconds": retry_after}
                if code in _BUDGET_ERROR_CODES:
                    retryable = False
                    custom_message = error.message
                    custom_details = dict(error.details) if error.details else None
        except asyncio.CancelledError:
            cancelled = True
            duration_ms = (time.perf_counter() - started_monotonic) * 1000.0
            self.tracker.finalize_attempt(
                step_id=step.step_id,
                agent_id=step.agent_id,
                attempt=attempt,
                status="cancelled",
                duration_ms=duration_ms,
                agent_metrics=None,
            )
            raise
        except BudgetExceededError as exc:
            code = exc.error_code
            retryable = False
            custom_message = str(exc)
            custom_details = exc.to_details()
        except TimeoutError:
            code = ErrorCode.TIMEOUT_ERROR
            retryable = True
        except RegistryError as exc:
            code = exc.error_code
        except Exception:
            # Do not expose untrusted exception text or validation inputs.
            code = ErrorCode.AGENT_EXECUTION_FAILED
        finally:
            current_attempt_attribution.reset(attempt_token)

        assert not cancelled
        duration_ms = (time.perf_counter() - started_monotonic) * 1000.0
        final_metrics = self.tracker.finalize_attempt(
            step_id=step.step_id,
            agent_id=step.agent_id,
            attempt=attempt,
            status="failed",
            duration_ms=duration_ms,
            error_code=code,
            agent_metrics=raw_metrics,
        )
        details: dict[str, object] = {
            "attempt": attempt,
            "max_attempts": self.policy.max_retries + 1,
        }
        if custom_details:
            details.update(custom_details)
        default_msg = {
            ErrorCode.TIMEOUT_ERROR: "Agent timed out.",
            ErrorCode.SEARCH_CONFIGURATION_ERROR: "Check the SEARCH_* settings and the Tavily API key.",
        }.get(code, "Agent step failed.")
        return ErrorResponse(
            error_code=code,
            message=custom_message or default_msg,
            run_id=context.run_id,
            step_id=step.step_id,
            agent_id=step.agent_id,
            retryable=retryable,
            details=details,  # type: ignore[arg-type]
        ), final_metrics


def _wall_duration_ms(state: RunState) -> float | None:
    if state.started_at is None or state.completed_at is None:
        return None
    return max(0.0, (state.completed_at - state.started_at).total_seconds() * 1000.0)
