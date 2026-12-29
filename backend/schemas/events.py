"""Typed event envelope and discriminated payload contracts for tracing and streaming."""

from typing import Annotated, Literal, Union
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import (
    EventType,
    MessageType,
    NonEmptyStr,
    ServiceType,
    UtcDatetime,
    utc_now,
)
from backend.schemas.errors import ErrorResponse

_FROZEN_EVENT_CONFIG = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class RunCreatedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    service: ServiceType
    user_input: NonEmptyStr


class RunStartedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    plan_id: NonEmptyStr | None = None


class RunCompletedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    final_result: dict[str, JsonValue] | None = None
    metrics: ExecutionMetrics | None = None


class RunFailedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    error: ErrorResponse
    metrics: ExecutionMetrics | None = None


class RunCancelledPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    reason: str | None = None


class RoutingDecision(BaseModel):
    """Stable codes for explaining the choice without storing free-form model text."""

    model_config = _FROZEN_EVENT_CONFIG

    strategy: Literal["single", "multi"]
    source: Literal["rules", "llm", "fallback"]
    signal: Literal["clear", "unmatched", "conflict", "negation", "topic"]
    level: Literal["simple", "standard", "advanced"]
    fallback: Literal["unavailable", "budget"] | None = None


class PlanSelectedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    plan_id: NonEmptyStr
    service: ServiceType
    step_count: int = Field(..., ge=1)
    routing: RoutingDecision | None = None


class AgentStartedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    agent_id: NonEmptyStr
    step_id: NonEmptyStr


class AgentCompletedPayload(BaseModel):
    """Payload recorded when an agent step completes, including replayable output."""

    model_config = _FROZEN_EVENT_CONFIG

    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    output: dict[str, JsonValue] = Field(default_factory=dict)
    output_keys: list[NonEmptyStr] = Field(default_factory=list)
    metrics: ExecutionMetrics | None = None


class AgentFailedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    error: ErrorResponse
    metrics: ExecutionMetrics | None = None


class MessageSentPayload(BaseModel):
    """Payload recorded when a message is sent, including replayable content."""

    model_config = _FROZEN_EVENT_CONFIG

    message_id: UUID
    sender: NonEmptyStr
    recipient: NonEmptyStr | None = None
    message_type: MessageType
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class ToolCalledPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    tool_name: NonEmptyStr
    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class ToolCompletedPayload(BaseModel):
    """Payload recorded when a tool call completes, including replayable result."""

    model_config = _FROZEN_EVENT_CONFIG

    tool_name: NonEmptyStr
    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    result: dict[str, JsonValue] = Field(default_factory=dict)
    metrics: ExecutionMetrics | None = None


class ToolFailedPayload(BaseModel):
    model_config = _FROZEN_EVENT_CONFIG

    tool_name: NonEmptyStr
    agent_id: NonEmptyStr
    step_id: NonEmptyStr
    error: ErrorResponse
    metrics: ExecutionMetrics | None = None


class BaseEvent(BaseModel):
    """Common frozen envelope shared by all typed MASE V2 events.

    Note: Model attributes are frozen via Pydantic (`frozen=True`). Deep immutability
    of nested JSON dictionaries across persistence is enforced by the future append-only Trace Store.
    """

    model_config = _FROZEN_EVENT_CONFIG

    event_id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    sequence_number: int = Field(..., ge=0)
    timestamp: UtcDatetime = Field(default_factory=utc_now)


class RunCreatedEvent(BaseEvent):
    event_type: Literal[EventType.RUN_CREATED] = EventType.RUN_CREATED
    payload: RunCreatedPayload


class RunStartedEvent(BaseEvent):
    event_type: Literal[EventType.RUN_STARTED] = EventType.RUN_STARTED
    payload: RunStartedPayload


class RunCompletedEvent(BaseEvent):
    event_type: Literal[EventType.RUN_COMPLETED] = EventType.RUN_COMPLETED
    payload: RunCompletedPayload


class RunFailedEvent(BaseEvent):
    event_type: Literal[EventType.RUN_FAILED] = EventType.RUN_FAILED
    payload: RunFailedPayload


class RunCancelledEvent(BaseEvent):
    event_type: Literal[EventType.RUN_CANCELLED] = EventType.RUN_CANCELLED
    payload: RunCancelledPayload


class PlanSelectedEvent(BaseEvent):
    event_type: Literal[EventType.PLAN_SELECTED] = EventType.PLAN_SELECTED
    payload: PlanSelectedPayload


class AgentStartedEvent(BaseEvent):
    event_type: Literal[EventType.AGENT_STARTED] = EventType.AGENT_STARTED
    payload: AgentStartedPayload


class AgentCompletedEvent(BaseEvent):
    event_type: Literal[EventType.AGENT_COMPLETED] = EventType.AGENT_COMPLETED
    payload: AgentCompletedPayload


class AgentFailedEvent(BaseEvent):
    event_type: Literal[EventType.AGENT_FAILED] = EventType.AGENT_FAILED
    payload: AgentFailedPayload


class MessageSentEvent(BaseEvent):
    event_type: Literal[EventType.MESSAGE_SENT] = EventType.MESSAGE_SENT
    payload: MessageSentPayload


class ToolCalledEvent(BaseEvent):
    event_type: Literal[EventType.TOOL_CALLED] = EventType.TOOL_CALLED
    payload: ToolCalledPayload


class ToolCompletedEvent(BaseEvent):
    event_type: Literal[EventType.TOOL_COMPLETED] = EventType.TOOL_COMPLETED
    payload: ToolCompletedPayload


class ToolFailedEvent(BaseEvent):
    event_type: Literal[EventType.TOOL_FAILED] = EventType.TOOL_FAILED
    payload: ToolFailedPayload


TraceEvent = Annotated[
    Union[
        RunCreatedEvent,
        RunStartedEvent,
        RunCompletedEvent,
        RunFailedEvent,
        RunCancelledEvent,
        PlanSelectedEvent,
        AgentStartedEvent,
        AgentCompletedEvent,
        AgentFailedEvent,
        MessageSentEvent,
        ToolCalledEvent,
        ToolCompletedEvent,
        ToolFailedEvent,
    ],
    Field(discriminator="event_type"),
]

TraceEventAdapter: TypeAdapter[TraceEvent] = TypeAdapter(TraceEvent)
