"""Agent definition, execution context, result, and metrics contracts."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from backend.schemas.enums import AgentExecutionStatus, NonEmptyStr, ServiceType
from backend.schemas.errors import ErrorResponse


class ExecutionMetrics(BaseModel):
    """Optional timing, model, token, and cost metrics for an execution."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    duration_ms: float | None = Field(default=None, ge=0.0)
    model_name: NonEmptyStr | None = None
    provider: NonEmptyStr | None = None
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    llm_calls: int | None = Field(default=None, ge=0)
    tool_calls: int | None = Field(default=None, ge=0)
    attempt: int | None = Field(default=None, ge=1)
    is_mock: bool | None = None
    cost_known: bool | None = None
    usage_reported: bool | None = None

    @model_validator(mode="after")
    def validate_token_counts(self) -> "ExecutionMetrics":
        """Ensure total_tokens equals prompt_tokens + completion_tokens when all are provided."""
        if (
            self.prompt_tokens is not None
            and self.completion_tokens is not None
            and self.total_tokens is not None
        ):
            expected = self.prompt_tokens + self.completion_tokens
            if self.total_tokens != expected:
                raise ValueError(
                    f"total_tokens ({self.total_tokens}) must equal "
                    f"prompt_tokens + completion_tokens ({expected})."
                )
        return self


class AgentDefinition(BaseModel):
    """Static metadata describing a registered agent and its capabilities."""

    model_config = ConfigDict(extra="forbid")

    agent_id: NonEmptyStr
    name: NonEmptyStr
    description: NonEmptyStr
    service: ServiceType
    capabilities: list[NonEmptyStr] = Field(default_factory=list)
    required_tools: list[NonEmptyStr] = Field(default_factory=list)


class AgentContext(BaseModel):
    """Runtime input passed to an agent for a single execution step."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: UUID
    step_id: NonEmptyStr
    user_input: NonEmptyStr
    previous_outputs: dict[str, JsonValue] = Field(default_factory=dict)
    metadata: dict[str, JsonValue] = Field(default_factory=dict)


class AgentResult(BaseModel):
    """Structured output returned by an agent after executing a step.

    Consistency rules:
    - SUCCESS: error must be None.
    - FAILED: error must be provided (not None).
    - SKIPPED: error must be None and output must be empty ({}).
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    output: dict[str, JsonValue] = Field(default_factory=dict)
    status: AgentExecutionStatus
    metrics: ExecutionMetrics | None = None
    error: ErrorResponse | None = None

    @model_validator(mode="after")
    def validate_status_consistency(self) -> "AgentResult":
        """Enforce consistency between status, output, and error."""
        if self.status == AgentExecutionStatus.SUCCESS and self.error is not None:
            raise ValueError("A successful AgentResult must not include an error.")
        if self.status == AgentExecutionStatus.FAILED and self.error is None:
            raise ValueError("A failed AgentResult must include an ErrorResponse.")
        if self.status == AgentExecutionStatus.SKIPPED:
            if self.error is not None:
                raise ValueError("A skipped AgentResult must not include an error.")
            if self.output:
                raise ValueError("A skipped AgentResult must have an empty output.")
        return self
