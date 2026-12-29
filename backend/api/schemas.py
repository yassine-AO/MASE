"""HTTP contracts using the engine's run, message, event and metrics types."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, computed_field, field_validator

from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import RunStatus, ServiceType, UtcDatetime
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import TraceEvent
from backend.schemas.message import Message
from backend.services.brainstorm.schemas import SynthesisOutput
from backend.services.document_analyzer.analysis import DocumentResult, Mode
from backend.services.research.schemas import ResearchResult


class CreateRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: ServiceType
    upload_id: UUID | None = None
    mode: Mode | None = None
    prompt: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=12000)]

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

    @computed_field
    @property
    def duration_ms(self) -> float | None:
        if self.started_at is None or self.completed_at is None:
            return None
        return (self.completed_at - self.started_at).total_seconds() * 1000


class RunDetail(RunSummary):
    user_input: str
    final_result: SynthesisOutput | DocumentResult | ResearchResult | None
    error: ErrorResponse | None
    metadata: dict[str, JsonValue] = Field(validation_alias="run_metadata")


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


class RunTrace(BaseModel):
    run: RunDetail
    messages: list[TraceMessage]
    events: list[TraceEvent]
    metrics: list[StepMetrics]


class UploadReceipt(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    upload_id: UUID
    original_name: str
    mime_type: str
    size_bytes: int
    uploaded_at: UtcDatetime
