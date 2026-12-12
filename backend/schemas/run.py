"""Isolated execution run state schema and lifecycle transitions."""

from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from backend.schemas.enums import NonEmptyStr, RunStatus, ServiceType, UtcDatetime, utc_now
from backend.schemas.errors import ErrorResponse

VALID_RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset({RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset({RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}),
    RunStatus.COMPLETED: frozenset(),
    RunStatus.FAILED: frozenset(),
    RunStatus.CANCELLED: frozenset(),
}


class RunState(BaseModel):
    """Isolated runtime state for a single MASE V2 execution run."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: UUID = Field(default_factory=uuid4)
    service: ServiceType
    user_input: NonEmptyStr
    status: RunStatus = RunStatus.PENDING
    plan_id: NonEmptyStr | None = None
    completed_steps: list[NonEmptyStr] = Field(default_factory=list)
    intermediate_outputs: dict[str, JsonValue] = Field(default_factory=dict)
    final_result: dict[str, JsonValue] | None = None
    errors: list[ErrorResponse] = Field(default_factory=list)
    created_at: UtcDatetime = Field(default_factory=utc_now)
    updated_at: UtcDatetime = Field(default_factory=utc_now)
    started_at: UtcDatetime | None = None
    completed_at: UtcDatetime | None = None

    def __setattr__(self, name: str, value: Any) -> None:
        """Prevent direct assignment to status; lifecycle changes must use transition_to()."""
        if name == "status":
            raise AttributeError(
                "RunState.status cannot be assigned directly; use transition_to()."
            )
        super().__setattr__(name, value)

    @model_validator(mode="after")
    def validate_lifecycle_invariants(self) -> "RunState":
        """Enforce timestamp ordering and status-specific field invariants."""
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot be earlier than created_at.")
        if self.started_at is not None:
            if self.started_at < self.created_at:
                raise ValueError("started_at cannot be earlier than created_at.")
            if self.updated_at < self.started_at:
                raise ValueError("updated_at cannot be earlier than started_at.")
        if self.completed_at is not None:
            if self.completed_at < self.created_at:
                raise ValueError("completed_at cannot be earlier than created_at.")
            if self.started_at is not None and self.completed_at < self.started_at:
                raise ValueError("completed_at cannot be earlier than started_at.")
            if self.updated_at < self.completed_at:
                raise ValueError("updated_at cannot be earlier than completed_at.")

        if self.status == RunStatus.PENDING:
            if self.started_at is not None or self.completed_at is not None:
                raise ValueError("PENDING run cannot have started_at or completed_at.")
            if self.final_result is not None:
                raise ValueError("PENDING run cannot have final_result.")
        elif self.status == RunStatus.RUNNING:
            if self.started_at is None:
                raise ValueError("RUNNING run must have started_at.")
            if self.completed_at is not None:
                raise ValueError("RUNNING run cannot have completed_at.")
            if self.final_result is not None:
                raise ValueError("RUNNING run cannot have final_result.")
        elif self.status == RunStatus.COMPLETED:
            if self.started_at is None or self.completed_at is None:
                raise ValueError("COMPLETED run must have started_at and completed_at.")
            if self.final_result is None:
                raise ValueError("COMPLETED run must have final_result.")
        elif self.status == RunStatus.FAILED:
            if self.completed_at is None:
                raise ValueError("FAILED run must have completed_at.")
            if not self.errors:
                raise ValueError("FAILED run must include at least one ErrorResponse.")
            if self.final_result is not None:
                raise ValueError("FAILED run cannot have final_result.")
        elif self.status == RunStatus.CANCELLED:
            if self.completed_at is None:
                raise ValueError("CANCELLED run must have completed_at.")
            if self.final_result is not None:
                raise ValueError("CANCELLED run cannot have final_result.")

        return self

    def can_transition_to(self, target_status: RunStatus) -> bool:
        """Return True if transitioning from current status to target_status is valid."""
        return target_status in VALID_RUN_TRANSITIONS[self.status]

    def transition_to(
        self,
        target_status: RunStatus,
        *,
        final_result: dict[str, JsonValue] | None = None,
        error: ErrorResponse | None = None,
    ) -> None:
        """Atomically validate and apply a lifecycle status transition."""
        if not self.can_transition_to(target_status):
            raise ValueError(
                f"Invalid run status transition from '{self.status.value}' to '{target_status.value}'."
            )

        now = utc_now()
        candidate_errors = list(self.errors)
        if target_status == RunStatus.FAILED and error is not None:
            candidate_errors.append(error)

        candidate_final_result = (
            final_result if final_result is not None else self.final_result
        )

        candidate_started_at = self.started_at
        candidate_completed_at = self.completed_at
        if target_status == RunStatus.RUNNING and candidate_started_at is None:
            candidate_started_at = now
        elif target_status in {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED}:
            candidate_completed_at = now

        candidate_data = {
            "run_id": self.run_id,
            "service": self.service,
            "user_input": self.user_input,
            "status": target_status,
            "plan_id": self.plan_id,
            "completed_steps": list(self.completed_steps),
            "intermediate_outputs": dict(self.intermediate_outputs),
            "final_result": candidate_final_result,
            "errors": candidate_errors,
            "created_at": self.created_at,
            "updated_at": now,
            "started_at": candidate_started_at,
            "completed_at": candidate_completed_at,
        }

        validated = RunState.model_validate(candidate_data)

        object.__setattr__(self, "status", validated.status)
        object.__setattr__(self, "final_result", validated.final_result)
        object.__setattr__(self, "errors", validated.errors)
        object.__setattr__(self, "updated_at", validated.updated_at)
        object.__setattr__(self, "started_at", validated.started_at)
        object.__setattr__(self, "completed_at", validated.completed_at)
