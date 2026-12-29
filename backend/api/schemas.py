"""HTTP contracts using the engine's run, message, event and metrics types."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, computed_field, field_validator

from backend.core.orchestrator.execution_policy import ExecutionPolicy
from backend.core.trace.replay import ReplaySnapshot
from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import RunStatus, ServiceType, UtcDatetime
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import TraceEvent
from backend.schemas.message import Message
from backend.schemas.metrics import RunExecutionSummary
from backend.services.brainstorm.schemas import SynthesisOutput
from backend.services.document_analyzer.analysis import DocumentResult, Mode
from backend.services.research.schemas import ResearchResult


class CreateRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: ServiceType
    upload_id: UUID | None = None
    mode: Mode | None = None
    prompt: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=12000)]
    execution_policy: ExecutionPolicy | None = None

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Prompt cannot contain NUL characters.")
        value.encode("utf-8")
        return value


class RunAccepted(BaseModel):
    run_id: UUID
    status: RunStatus
    run_url: str
    trace_url: str
    events_url: str


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    run_id: UUID
    service: ServiceType
    plan_id: str | None
    status: RunStatus
    created_at: UtcDatetime
    updated_at: UtcDatetime
    started_at: UtcDatetime | None
    completed_at: UtcDatetime | None
    execution_summary: RunExecutionSummary | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def duration_ms(self) -> float | None:
        if self.execution_summary is not None:
            return self.execution_summary.duration_ms
        if self.started_at is None or self.completed_at is None:
            return None
        return (self.completed_at - self.started_at).total_seconds() * 1000

    @computed_field
    @property
    def total_tokens(self) -> int | None:
        return self.execution_summary.total_tokens if self.execution_summary else None

    @computed_field
    @property
    def llm_calls(self) -> int | None:
        return self.execution_summary.llm_calls if self.execution_summary else None

    @computed_field
    @property
    def estimated_cost_usd(self) -> float | None:
        return self.execution_summary.estimated_cost_usd if self.execution_summary else None

    @computed_field
    @property
    def cost_known(self) -> bool | None:
        return self.execution_summary.cost_known if self.execution_summary else None

    @computed_field
    @property
    def limit_exceeded(self) -> str | None:
        return self.execution_summary.limit_exceeded if self.execution_summary else None


class RunDetail(RunSummary):
    user_input: str
    final_result: SynthesisOutput | DocumentResult | ResearchResult | None
    error: ErrorResponse | None
    metadata: dict[str, JsonValue] = Field(validation_alias="run_metadata")
    execution_policy: ExecutionPolicy | None = None
    execution_summary: RunExecutionSummary | None = None


class HistoryPage(BaseModel):
    items: list[RunSummary]
    limit: int
    offset: int
    next_offset: int | None


class TraceMessage(Message):
    model_config = ConfigDict(from_attributes=True)
    sequence_number: int


class StepMetrics(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    run_id: UUID
    agent_id: str
    step_id: str
    attempts: int
    metrics: ExecutionMetrics | None
    attempt_history: list[dict[str, JsonValue]] | None = None


class RunTrace(BaseModel):
    run: RunDetail
    messages: list[TraceMessage]
    events: list[TraceEvent]
    metrics: list[StepMetrics]


class RunReplayResponse(BaseModel):
    run: RunDetail
    replay: ReplaySnapshot


class UploadReceipt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    upload_id: UUID
    original_name: str
    mime_type: str
    size_bytes: int
    uploaded_at: UtcDatetime
