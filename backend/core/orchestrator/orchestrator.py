"""Execute a validated plan with isolated state and typed inter-agent messages."""

import asyncio

from backend.core.memory import RunMemory
from backend.core.message_bus import EventStream, MessageBus
from backend.core.orchestrator.agent_resolver import AgentResolver
from backend.core.orchestrator.execution_policy import ExecutionPolicy
from backend.core.orchestrator.scheduler import DependencyScheduler
from backend.core.registry import RegistryError
from backend.schemas import events
from backend.schemas.agent import AgentContext, AgentResult
from backend.schemas.enums import AgentExecutionStatus, ErrorCode, MessageType
from backend.schemas.errors import ErrorResponse
from backend.schemas.message import Message
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.run import RunState


class Orchestrator:
    """Reuse the resolver across runs. Pass a fresh stream to observe a run."""

    def __init__(
        self, resolver: AgentResolver, *, policy: ExecutionPolicy | None = None
    ) -> None:
        self._policy = policy if policy is not None else ExecutionPolicy()
        self._resolver = resolver

    async def execute(
        self, run_state: RunState, plan: ExecutionPlan, *, stream: EventStream | None = None
    ) -> RunState:
        """Return a terminal snapshot without modifying the caller's pending state."""
        if stream is None:
            stream = EventStream(run_state.run_id)
        elif stream.run_id != run_state.run_id or stream.history():
            raise ValueError("Expected an empty event stream for this run.")
        execution = _Execution(self._resolver, run_state, plan, stream, self._policy)
        return await execution.run()


class _Execution:
    """Own all mutable resources for one invocation."""

    def __init__(
        self, resolver: AgentResolver, state: RunState, plan: ExecutionPlan,
        stream: EventStream, policy: ExecutionPolicy,
    ) -> None:
        self.policy = policy
        self.resolver = resolver
        self.service = state.service
        self.scheduler = DependencyScheduler(plan)
        self.memory = RunMemory(state, plan)
        self.stream = stream
        self.agents = {step.step_id: step.agent_id for step in plan.steps}
        self.bus = MessageBus(stream, self.agents.values())

    async def run(self) -> RunState:
        state = self.memory.snapshot()
        self.stream.publish(events.RunCreatedPayload(
            service=state.service, user_input=state.user_input
        ))
        self.stream.publish(events.PlanSelectedPayload(
            plan_id=state.plan_id, service=state.service, step_count=len(self.agents)
        ))
        self.memory.start()
        self.stream.publish(events.RunStartedPayload(plan_id=state.plan_id))
        try:
            error = await self._schedule()
        except asyncio.CancelledError:
            self.memory.cancel()
            self.stream.publish(events.RunCancelledPayload())
            raise

        if error is not None:
            self.memory.fail(error)
            self.stream.publish(events.RunFailedPayload(error=error))
        else:
            self.memory.complete()
            result = self.memory.snapshot()
            self.stream.publish(events.RunCompletedPayload(final_result=result.final_result))
            return result
        return self.memory.snapshot()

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
            self.stream.publish(events.AgentStartedPayload(
                agent_id=step.agent_id, step_id=step.step_id
            ))
            outcome = await self._attempt(step, context, attempt)
            # An agent may translate a cancellation into a provider exception.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise asyncio.CancelledError
            if isinstance(outcome, AgentResult):
                self.memory.record_success(context, outcome)
                self.stream.publish(events.AgentCompletedPayload(
                    agent_id=step.agent_id, step_id=step.step_id,
                    output=outcome.output, metrics=outcome.metrics,
                ))
                return None

            self.stream.publish(events.AgentFailedPayload(
                agent_id=step.agent_id, step_id=step.step_id, error=outcome
            ))
            if not outcome.retryable or attempt > self.policy.max_retries:
                return outcome
            attempt += 1
            await asyncio.sleep(self.policy.retry_delay_seconds)

    async def _attempt(
        self, step: ExecutionStep, context: AgentContext, attempt: int
    ) -> AgentResult | ErrorResponse:
        code = ErrorCode.AGENT_EXECUTION_FAILED
        retryable = False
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
            if result.status == AgentExecutionStatus.SUCCESS:
                return result
            if result.error is not None:
                error = result.error
                if (error.run_id not in (None, context.run_id)
                        or error.step_id not in (None, step.step_id)
                        or error.agent_id not in (None, step.agent_id)):
                    raise ValueError("Mismatched error identifiers.")
                code = error.error_code
                retryable = error.retryable
        except TimeoutError:
            code = ErrorCode.TIMEOUT_ERROR
            retryable = True
        except RegistryError as exc:
            code = exc.error_code
        except Exception:
            # Do not expose untrusted exception text or validation inputs.
            code = ErrorCode.AGENT_EXECUTION_FAILED

        return ErrorResponse(
            error_code=code,
            message={
                ErrorCode.TIMEOUT_ERROR: "Agent timed out.",
                ErrorCode.SEARCH_CONFIGURATION_ERROR: "Check the SEARCH_* settings and the Tavily API key.",
            }.get(code, "Agent step failed."),
            run_id=context.run_id,
            step_id=step.step_id,
            agent_id=step.agent_id,
            retryable=retryable,
            details={"attempt": attempt, "max_attempts": self.policy.max_retries + 1},
        )
