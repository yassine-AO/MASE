"""In-memory PlanRegistry for validated ExecutionPlan definitions."""

from collections import deque

from pydantic import ValidationError

from backend.core.registry.agent_registry import AgentRegistry
from backend.core.registry.exceptions import (
    AgentNotFoundError,
    CrossServiceAgentError,
    DuplicatePlanError,
    InvalidPlanError,
    PlanNotFoundError,
    sanitize_validation_errors,
)
from backend.schemas.enums import ServiceType
from backend.schemas.plan import ExecutionPlan


_PLAN_ALLOWED_LOC_FIELDS = frozenset(
    {
        "plan_id",
        "service",
        "steps",
        "final_step_id",
        "step_id",
        "agent_id",
        "depends_on",
        "description",
    }
)


def _clone_validated_plan(plan: ExecutionPlan) -> ExecutionPlan:
    """Revalidate and deep-clone an ExecutionPlan to prevent shared mutation."""
    return ExecutionPlan.model_validate(
        plan.model_dump(mode="python", warnings=False)
    )


def _normalize_service_filter(service: ServiceType | None) -> ServiceType | None:
    """Validate an optional ServiceType filter strictly."""
    if service is None:
        return None
    if isinstance(service, ServiceType):
        return service
    raise InvalidPlanError(
        f"Invalid service filter type: {type(service).__name__}. Expected ServiceType.",
        reason="INVALID_SERVICE_FILTER",
        details={"received_type": type(service).__name__},
    )


def _find_disconnected_steps(plan: ExecutionPlan) -> list[str]:
    """Return sorted step IDs that do not contribute directly or transitively to final_step_id.

    Provisional MVP catalogue invariant: every step in a registered plan must be
    reachable backwards from ``final_step_id`` via ``depends_on`` edges so there
    are no disconnected or auxiliary branches.
    """
    step_map = {step.step_id: step for step in plan.steps}
    reachable: set[str] = {plan.final_step_id}
    queue: deque[str] = deque([plan.final_step_id])

    while queue:
        current_id = queue.popleft()
        for dep_id in step_map[current_id].depends_on:
            if dep_id not in reachable:
                reachable.add(dep_id)
                queue.append(dep_id)

    return sorted(sid for sid in step_map if sid not in reachable)


class PlanRegistry:
    """Registry storing validated ExecutionPlan configurations."""

    def __init__(self, agent_registry: AgentRegistry) -> None:
        if not isinstance(agent_registry, AgentRegistry):
            raise TypeError(
                f"Expected AgentRegistry instance, got {type(agent_registry).__name__}."
            )
        self._agent_registry = agent_registry
        self._plans: dict[str, ExecutionPlan] = {}

    def validate_plan(self, plan: ExecutionPlan) -> ExecutionPlan:
        """Validate an ExecutionPlan against schema, DAG, connectivity, and AgentRegistry rules.

        Returns a fresh, validated defensive copy without modifying the registry.
        """
        if not isinstance(plan, ExecutionPlan):
            raise InvalidPlanError(
                f"Expected ExecutionPlan instance, got {type(plan).__name__}.",
                details={"received_type": type(plan).__name__},
            )

        try:
            validated = _clone_validated_plan(plan)
        except ValidationError as exc:
            raise InvalidPlanError(
                f"ExecutionPlan failed structural validation: {exc.error_count()} error(s).",
                details=sanitize_validation_errors(
                    exc, allowed_fields=_PLAN_ALLOWED_LOC_FIELDS
                ),
            ) from None

        disconnected = _find_disconnected_steps(validated)
        if disconnected:
            raise InvalidPlanError(
                f"ExecutionPlan contains {len(disconnected)} disconnected step(s) "
                "not contributing to final_step_id.",
                reason="DISCONNECTED_STEP",
                details={
                    "disconnected_count": len(disconnected),
                },
            )

        for index, step in enumerate(validated.steps):
            try:
                agent_def = self._agent_registry.get(step.agent_id)
            except AgentNotFoundError:
                raise AgentNotFoundError(
                    f"Plan step at index {index} references an unregistered agent.",
                    details={"step_index": index},
                ) from None

            if agent_def.service != validated.service:
                raise CrossServiceAgentError(
                    f"Plan (service '{validated.service.value}') step at index {index} "
                    f"references an agent belonging to service '{agent_def.service.value}'.",
                    details={
                        "step_index": index,
                        "plan_service": validated.service.value,
                        "agent_service": agent_def.service.value,
                    },
                )

        return validated

    def register(self, plan: ExecutionPlan) -> None:
        """Validate and register an ExecutionPlan by its unique plan_id."""
        validated = self.validate_plan(plan)

        if validated.plan_id in self._plans:
            raise DuplicatePlanError(
                "A plan with the same identifier is already registered.",
                details={"plan_id_length": len(validated.plan_id)},
            )

        self._plans[validated.plan_id] = validated

    def get(self, plan_id: str) -> ExecutionPlan:
        """Return a defensive copy of the registered ExecutionPlan for plan_id."""
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise PlanNotFoundError(
                "Plan ID must be a non-empty string.",
                details={"received_type": type(plan_id).__name__},
            )

        plan = self._plans.get(plan_id)
        if plan is None:
            raise PlanNotFoundError(
                "Requested plan is not registered.",
                details={"plan_id_length": len(plan_id)},
            )

        return _clone_validated_plan(plan)

    def contains(self, plan_id: str) -> bool:
        """Return True if a plan with plan_id is registered."""
        if not isinstance(plan_id, str) or not plan_id:
            return False
        return plan_id in self._plans

    def list_plans(
        self,
        service: ServiceType | None = None,
    ) -> list[ExecutionPlan]:
        """Return defensive copies of registered plans in deterministic ID order."""
        service_filter = _normalize_service_filter(service)
        return [
            _clone_validated_plan(plan)
            for plan_id, plan in sorted(self._plans.items(), key=lambda item: item[0])
            if service_filter is None or plan.service == service_filter
        ]
