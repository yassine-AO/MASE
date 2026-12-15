"""Isolated working state and dependency-scoped inputs for one execution."""

from backend.schemas.agent import AgentContext, AgentResult
from backend.schemas.enums import AgentExecutionStatus, RunStatus, utc_now
from backend.schemas.errors import ErrorResponse
from backend.schemas.plan import ExecutionPlan, ExecutionStep
from backend.schemas.run import RunState


class RunMemory:
    """Own a fresh run. The orchestrator controls transitions and reads snapshots.

    Methods are synchronous so an asyncio task cannot yield mid-update. Agents
    receive independent contexts and never access the mutable state directly.
    """

    def __init__(self, state: RunState, plan: ExecutionPlan) -> None:
        if state.service != plan.service or state.plan_id not in (None, plan.plan_id):
            raise ValueError("Run and plan do not match.")
        if state.status != RunStatus.PENDING or state.completed_steps or state.intermediate_outputs:
            raise ValueError("Expected a fresh pending run.")
        self._state = state.model_copy(deep=True)
        self._state.plan_id = plan.plan_id
        self._final_step_id = plan.final_step_id
        self._steps = {s.step_id: s.model_copy(deep=True) for s in plan.steps}

    def snapshot(self) -> RunState:
        return self._state.model_copy(deep=True)

    def start(self) -> None:
        self._state.transition_to(RunStatus.RUNNING)

    def _ready_step(self, step_id: str) -> ExecutionStep:
        if self._state.status != RunStatus.RUNNING:
            raise ValueError("Run is not active.")
        step = self._steps.get(step_id)
        if step is None:
            raise ValueError("Unknown step.")
        outputs = self._state.intermediate_outputs
        if step_id in outputs:
            raise ValueError("Step already completed.")
        if any(dep not in outputs for dep in step.depends_on):
            raise ValueError("Step dependencies are incomplete.")
        return step

    def context_for(self, step_id: str) -> AgentContext:
        """Include all successful ancestors, excluding unrelated parallel branches."""
        step = self._ready_step(step_id)
        pending = list(step.depends_on)
        ancestors: set[str] = set()
        while pending:
            dep = pending.pop()
            if dep not in ancestors:
                ancestors.add(dep)
                pending.extend(self._steps[dep].depends_on)

        outputs = self._state.intermediate_outputs
        return AgentContext(
            run_id=self._state.run_id,
            step_id=step_id,
            user_input=self._state.user_input,
            previous_outputs={key: outputs[key] for key in sorted(ancestors)},
        )

    def record_success(self, context: AgentContext, result: AgentResult) -> None:
        """Bind the result to its originating context because AgentResult has no run_id."""
        if context.run_id != self._state.run_id or context.step_id != result.step_id:
            raise ValueError("Result does not match the run or step.")
        step = self._ready_step(context.step_id)
        if result.agent_id != step.agent_id or result.status != AgentExecutionStatus.SUCCESS:
            raise ValueError("Expected a successful result from the assigned agent.")
        # Revalidate mutable agent output before committing any state changes.
        validated = AgentResult.model_validate(result.model_dump(warnings=False))
        self._state.intermediate_outputs[step.step_id] = validated.output
        self._state.completed_steps.append(step.step_id)
        self._state.updated_at = utc_now()

    def complete(self) -> None:
        if len(self._state.completed_steps) != len(self._steps):
            raise ValueError("All steps must complete before finishing the run.")
        self._state.transition_to(
            RunStatus.COMPLETED,
            final_result=self._state.intermediate_outputs[self._final_step_id],
        )

    def fail(self, error: ErrorResponse) -> None:
        if error.run_id is not None and error.run_id != self._state.run_id:
            raise ValueError("Error belongs to another run.")
        self._state.transition_to(RunStatus.FAILED, error=error.model_copy(deep=True))

    def cancel(self) -> None:
        self._state.transition_to(RunStatus.CANCELLED)
