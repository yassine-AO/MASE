"""Observability, budget, and cost summary contracts for MASE V2 runs."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.schemas.enums import ErrorCode, NonEmptyStr, RunStatus, ServiceType


class AttemptMetricRecord(BaseModel):
    """Per-attempt execution metrics attributed to a single step attempt."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: UUID
    service: ServiceType
    plan_id: NonEmptyStr | None = None
    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    attempt: int = Field(ge=1)
    status: Literal["success", "failed", "cancelled"]
    error_code: ErrorCode | None = None
    provider: NonEmptyStr | None = None
    model_name: NonEmptyStr | None = None
    duration_ms: float | None = Field(default=None, ge=0.0)
    llm_duration_ms: float = Field(default=0.0, ge=0.0)
    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    estimated_tokens: int = Field(default=0, ge=0)
    unknown_usage_calls: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    cost_known: bool = False
    is_mock: bool = False


class AggregateMetricBreakdown(BaseModel):
    """Aggregated non-double-counted metrics grouped by step or agent."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    duration_ms: float = Field(default=0.0, ge=0.0)
    llm_duration_ms: float = Field(default=0.0, ge=0.0)
    attempts: int = Field(default=0, ge=0)
    llm_calls: int = Field(default=0, ge=0)
    tool_calls: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    cost_known: bool = False
    unknown_usage_calls: int = Field(default=0, ge=0)


class BudgetSnapshot(BaseModel):
    """Configured limits, remaining capacity, and reservation counters for a run."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    max_llm_calls: int | None = Field(default=None, ge=0)
    remaining_llm_calls: int | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    remaining_tokens: int | None = Field(default=None, ge=0)
    max_cost_usd: float | None = Field(default=None, ge=0.0)
    remaining_cost_usd: float | None = Field(default=None, ge=0.0)
    max_tool_calls: int | None = Field(default=None, ge=0)
    remaining_tool_calls: int | None = Field(default=None, ge=0)
    run_timeout_seconds: float | None = Field(default=None, gt=0.0)
    remaining_run_seconds: float | None = Field(default=None, ge=0.0)
    in_flight_llm_calls: int = Field(default=0, ge=0)
    reserved_tokens: int = Field(default=0, ge=0)
    reserved_cost_usd: float = Field(default=0.0, ge=0.0)
    llm_calls_blocked: int = Field(default=0, ge=0)
    tool_calls_blocked: int = Field(default=0, ge=0)


class RunExecutionSummary(BaseModel):
    """Complete run-level execution, latency, budget, token, and cost summary."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: UUID
    service: ServiceType
    plan_id: NonEmptyStr | None = None
    status: RunStatus
    error_code: ErrorCode | None = None
    termination_reason: str | None = None
    limit_exceeded: str | None = None

    duration_ms: float | None = Field(default=None, ge=0.0)
    agent_duration_ms: float = Field(default=0.0, ge=0.0)
    llm_duration_ms: float = Field(default=0.0, ge=0.0)
    retry_wait_ms: float = Field(default=0.0, ge=0.0)

    llm_calls: int = Field(default=0, ge=0)
    llm_calls_completed: int = Field(default=0, ge=0)
    llm_calls_failed: int = Field(default=0, ge=0)
    llm_calls_blocked: int = Field(default=0, ge=0)

    tool_calls: int = Field(default=0, ge=0)
    tool_calls_completed: int = Field(default=0, ge=0)
    tool_calls_failed: int = Field(default=0, ge=0)
    tool_calls_blocked: int = Field(default=0, ge=0)

    reported_prompt_tokens: int = Field(default=0, ge=0)
    reported_completion_tokens: int = Field(default=0, ge=0)
    reported_total_tokens: int = Field(default=0, ge=0)
    estimated_prompt_tokens: int = Field(default=0, ge=0)
    estimated_completion_tokens: int = Field(default=0, ge=0)
    estimated_total_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    unknown_usage_calls: int = Field(default=0, ge=0)
    usage_reported: bool = True

    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    known_partial_cost_usd: float | None = Field(default=None, ge=0.0)
    cost_known: bool = False
    cost_status: Literal[
        "estimated",
        "estimated_synthetic",
        "partial",
        "unknown",
        "not_applicable_mock",
    ] = "unknown"
    is_mock: bool = False

    budget: BudgetSnapshot
    by_agent: dict[str, AggregateMetricBreakdown] = Field(default_factory=dict)
    by_step: dict[str, AggregateMetricBreakdown] = Field(default_factory=dict)
    attempts: list[AttemptMetricRecord] = Field(default_factory=list)
