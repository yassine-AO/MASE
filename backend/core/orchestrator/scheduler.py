"""Incremental dependency scheduling for a single execution plan."""

from graphlib import TopologicalSorter

from backend.core.registry import InvalidPlanError
from backend.schemas.plan import ExecutionPlan, ExecutionStep


class DependencyScheduler:
    """Claim ready steps once and release their dependents on success.

    A single orchestrator drives this scheduler. Retries keep their existing
    claim. On failure or cancellation the orchestrator discards the scheduler.
    """

    def __init__(self, plan: ExecutionPlan) -> None:
        # Revalidate mutable plans before graphlib can treat unknown dependencies
        # as additional root nodes. Keep a private copy for this run.
        try:
            snapshot = ExecutionPlan.model_validate(plan.model_dump(warnings=False))
        except (ValueError, TypeError):
            raise InvalidPlanError("Invalid execution plan for scheduling.") from None

        self._steps = {step.step_id: step for step in snapshot.steps}
        self._graph = TopologicalSorter({
            step_id: step.depends_on for step_id, step in self._steps.items()
        })
        self._graph.prepare()

    def claim_ready(self) -> tuple[ExecutionStep, ...]:
        """Return newly runnable steps in stable ID order, including parallel siblings."""
        return tuple(
            self._steps[step_id].model_copy(deep=True)
            for step_id in sorted(self._graph.get_ready())
        )

    def mark_succeeded(self, step_id: str) -> None:
        """Only claimed, unfinished steps can unlock their successors."""
        try:
            self._graph.done(step_id)
        except (ValueError, TypeError):
            raise ValueError("Expected an active step.") from None

    @property
    def is_complete(self) -> bool:
        """An empty ready set can also mean that work is still in flight."""
        return not self._graph.is_active()
