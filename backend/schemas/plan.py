"""Execution plan and step dependency schemas."""

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.schemas.enums import NonEmptyStr, ServiceType


class ExecutionStep(BaseModel):
    """A single agent step within an execution plan."""

    model_config = ConfigDict(extra="forbid")

    step_id: NonEmptyStr
    agent_id: NonEmptyStr
    depends_on: list[NonEmptyStr] = Field(default_factory=list)
    description: str | None = None

    @model_validator(mode="after")
    def validate_unique_dependencies(self) -> "ExecutionStep":
        """Reject duplicate dependency references on the same step."""
        if len(self.depends_on) != len(set(self.depends_on)):
            raise ValueError(
                f"Step '{self.step_id}' contains duplicate dependency references."
            )
        return self


class ExecutionPlan(BaseModel):
    """Directed acyclic graph (DAG) of steps for a service execution.

    Note: Disconnected or auxiliary steps (steps not on a path to final_step_id)
    are permitted by the schema; the future orchestrator decides whether to execute
    all steps or only ancestors of final_step_id. However, final_step_id must be a
    terminal node (no other step may depend on it).
    """

    model_config = ConfigDict(extra="forbid")

    plan_id: NonEmptyStr
    service: ServiceType
    steps: list[ExecutionStep] = Field(..., min_length=1)
    final_step_id: NonEmptyStr

    @model_validator(mode="after")
    def validate_plan_graph(self) -> "ExecutionPlan":
        """Validate step uniqueness, dependencies, terminal final step, and acyclicity."""
        if not self.steps:
            raise ValueError("ExecutionPlan must contain at least one step.")

        step_map: dict[str, ExecutionStep] = {}
        for step in self.steps:
            if step.step_id in step_map:
                raise ValueError(f"Duplicate step_id '{step.step_id}' in execution plan.")
            step_map[step.step_id] = step

        if self.final_step_id not in step_map:
            raise ValueError(
                f"final_step_id '{self.final_step_id}' does not match any step in the plan."
            )

        for step in self.steps:
            for dep in step.depends_on:
                if dep == step.step_id:
                    raise ValueError(f"Step '{step.step_id}' cannot depend on itself.")
                if dep not in step_map:
                    raise ValueError(
                        f"Step '{step.step_id}' depends on unknown step '{dep}'."
                    )

        # 3-state DFS cycle detection: 0 = unvisited, 1 = visiting, 2 = visited
        state: dict[str, int] = {sid: 0 for sid in step_map}

        def has_cycle(step_id: str) -> bool:
            state[step_id] = 1
            for dep in step_map[step_id].depends_on:
                if state[dep] == 1:
                    return True
                if state[dep] == 0 and has_cycle(dep):
                    return True
            state[step_id] = 2
            return False

        for sid in step_map:
            if state[sid] == 0 and has_cycle(sid):
                raise ValueError("ExecutionPlan contains a circular dependency.")

        for step in self.steps:
            if self.final_step_id in step.depends_on:
                raise ValueError(
                    f"final_step_id '{self.final_step_id}' must be terminal, "
                    f"but step '{step.step_id}' depends on it."
                )

        return self
