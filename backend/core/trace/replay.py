"""Deterministic, zero-execution trace replay from persisted TraceEvent snapshots."""

from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backend.schemas import events
from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import EventType, RunStatus, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.message import Message

_TERMINAL_STATUS_MAP: dict[EventType, RunStatus] = {
    EventType.RUN_COMPLETED: RunStatus.COMPLETED,
    EventType.RUN_FAILED: RunStatus.FAILED,
    EventType.RUN_CANCELLED: RunStatus.CANCELLED,
}


class TraceIntegrityError(ValueError):
    """Raised when a persisted trace has missing, duplicate, or inconsistent events."""


class ReplayedStepState(BaseModel):
    """Step execution state reconstructed solely from recorded events."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    step_id: str
    agent_id: str
    status: Literal["running", "completed", "failed", "cancelled"]
    attempts: int = Field(ge=1)
    output: dict[str, JsonValue] | None = None
    error: ErrorResponse | None = None
    metrics: ExecutionMetrics | None = None


class ReplayedToolCall(BaseModel):
    """Tool invocation state reconstructed solely from recorded events."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    sequence_number: int = Field(ge=1)
    tool_name: str
    agent_id: str
    step_id: str
    status: Literal["called", "completed", "failed"]
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    result: dict[str, JsonValue] | None = None
    error: ErrorResponse | None = None
    metrics: ExecutionMetrics | None = None


class ReplaySnapshot(BaseModel):
    """Complete or prefix simulation state replayed without calling any LLM, tool, or agent."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    run_id: UUID
    service: ServiceType | None = None
    user_input: str | None = None
    plan_id: str | None = None
    status: RunStatus
    replay_mode: Literal["persisted_trace_only"] = "persisted_trace_only"
    replayed_without_execution: bool = True
    integrity_verified: bool = True
    event_count: int = Field(ge=0)
    last_sequence: int = Field(ge=0)
    terminal_event_type: EventType | None = None
    is_terminal: bool
    events: list[events.TraceEvent]
    messages: list[Message]
    steps: list[ReplayedStepState]
    tool_calls: list[ReplayedToolCall]
    final_result: dict[str, JsonValue] | None = None
    error: ErrorResponse | None = None
    cancel_reason: str | None = None
    metrics: ExecutionMetrics | None = None


def replay_events(
    recorded_events: Sequence[events.TraceEvent],
    *,
    expected_run_id: UUID | None = None,
    up_to_sequence: int | None = None,
    require_complete_prefix: bool = True,
) -> ReplaySnapshot:
    """Reconstruct run state strictly from persisted TraceEvents with zero side effects."""
    if not recorded_events:
        if expected_run_id is None:
            raise TraceIntegrityError("Cannot replay an empty trace without run_id.")
        return ReplaySnapshot(
            run_id=expected_run_id,
            status=RunStatus.PENDING,
            event_count=0,
            last_sequence=0,
            is_terminal=False,
            events=[],
            messages=[],
            steps=[],
            tool_calls=[],
        )

    validated_events: list[events.TraceEvent] = []
    seen_event_ids: set[UUID] = set()
    seen_sequences: set[int] = set()
    run_id = expected_run_id

    for index, raw_event in enumerate(recorded_events, start=1):
        event = events.TraceEventAdapter.validate_python(
            raw_event.model_dump(mode="python", warnings=False)
        )
        if run_id is None:
            run_id = event.run_id
        elif event.run_id != run_id:
            raise TraceIntegrityError(
                f"Event {event.sequence_number} belongs to run {event.run_id}, expected {run_id}."
            )
        if event.event_id in seen_event_ids:
            raise TraceIntegrityError(f"Duplicate event_id detected: {event.event_id}.")
        seen_event_ids.add(event.event_id)

        if event.sequence_number in seen_sequences:
            raise TraceIntegrityError(
                f"Duplicate sequence_number detected: {event.sequence_number}."
            )
        seen_sequences.add(event.sequence_number)

        if require_complete_prefix and event.sequence_number != index:
            raise TraceIntegrityError(
                f"Expected sequence_number {index}, got {event.sequence_number}."
            )
        if validated_events and event.sequence_number <= validated_events[-1].sequence_number:
            raise TraceIntegrityError(
                "Trace events are not ordered by strictly increasing sequence_number."
            )
        validated_events.append(event)

    assert run_id is not None

    # Validate terminal invariant on the full trace before slicing for scrub playback.
    for index, event in enumerate(validated_events):
        if event.event_type in _TERMINAL_STATUS_MAP and index != len(validated_events) - 1:
            raise TraceIntegrityError(
                f"Terminal event {event.event_type.value} appeared before the end of the trace."
            )

    if up_to_sequence is not None:
        if up_to_sequence < 0 or up_to_sequence > validated_events[-1].sequence_number:
            raise TraceIntegrityError(
                f"Invalid replay cursor {up_to_sequence} for last_sequence {validated_events[-1].sequence_number}."
            )
        active_events = [e for e in validated_events if e.sequence_number <= up_to_sequence]
    else:
        active_events = validated_events

    service: ServiceType | None = None
    user_input: str | None = None
    plan_id: str | None = None
    status = RunStatus.PENDING
    messages: list[Message] = []
    steps_by_id: dict[str, ReplayedStepState] = {}
    step_order: list[str] = []
    tool_calls: list[ReplayedToolCall] = []
    open_tools: dict[tuple[str, str, str], int] = {}
    final_result: dict[str, JsonValue] | None = None
    error: ErrorResponse | None = None
    cancel_reason: str | None = None
    run_metrics: ExecutionMetrics | None = None
    terminal_event_type: EventType | None = None

    for event in active_events:
        if isinstance(event, events.RunCreatedEvent):
            service = event.payload.service
            user_input = event.payload.user_input
        elif isinstance(event, events.PlanSelectedEvent):
            service = event.payload.service
            plan_id = event.payload.plan_id
        elif isinstance(event, events.RunStartedEvent):
            status = RunStatus.RUNNING
            if event.payload.plan_id is not None:
                plan_id = event.payload.plan_id
        elif isinstance(event, events.AgentStartedEvent):
            sid = event.payload.step_id
            prev = steps_by_id.get(sid)
            if prev is None:
                step_order.append(sid)
                attempts = 1
            else:
                attempts = prev.attempts + 1
            steps_by_id[sid] = ReplayedStepState(
                step_id=sid,
                agent_id=event.payload.agent_id,
                status="running",
                attempts=attempts,
            )
        elif isinstance(event, events.AgentCompletedEvent):
            sid = event.payload.step_id
            prev = steps_by_id.get(sid)
            attempts = prev.attempts if prev is not None else 1
            steps_by_id[sid] = ReplayedStepState(
                step_id=sid,
                agent_id=event.payload.agent_id,
                status="completed",
                attempts=attempts,
                output=event.payload.output,
                metrics=event.payload.metrics,
            )
        elif isinstance(event, events.AgentFailedEvent):
            sid = event.payload.step_id
            prev = steps_by_id.get(sid)
            attempts = prev.attempts if prev is not None else 1
            steps_by_id[sid] = ReplayedStepState(
                step_id=sid,
                agent_id=event.payload.agent_id,
                status="failed",
                attempts=attempts,
                error=event.payload.error,
                metrics=event.payload.metrics,
            )
        elif isinstance(event, events.MessageSentEvent):
            messages.append(
                Message(
                    message_id=event.payload.message_id,
                    run_id=event.run_id,
                    sender=event.payload.sender,
                    recipient=event.payload.recipient,
                    message_type=event.payload.message_type,
                    payload=event.payload.payload,
                    timestamp=event.timestamp,
                )
            )
        elif isinstance(event, events.ToolCalledEvent):
            idx = len(tool_calls)
            tool_calls.append(
                ReplayedToolCall(
                    sequence_number=event.sequence_number,
                    tool_name=event.payload.tool_name,
                    agent_id=event.payload.agent_id,
                    step_id=event.payload.step_id,
                    status="called",
                    arguments=event.payload.arguments,
                )
            )
            open_tools[(event.payload.step_id, event.payload.agent_id, event.payload.tool_name)] = idx
        elif isinstance(event, events.ToolCompletedEvent):
            key = (event.payload.step_id, event.payload.agent_id, event.payload.tool_name)
            idx = open_tools.pop(key, None)
            if idx is not None:
                prev_tool = tool_calls[idx]
                tool_calls[idx] = prev_tool.model_copy(
                    update={
                        "status": "completed",
                        "result": event.payload.result,
                        "metrics": event.payload.metrics,
                    }
                )
            else:
                tool_calls.append(
                    ReplayedToolCall(
                        sequence_number=event.sequence_number,
                        tool_name=event.payload.tool_name,
                        agent_id=event.payload.agent_id,
                        step_id=event.payload.step_id,
                        status="completed",
                        result=event.payload.result,
                        metrics=event.payload.metrics,
                    )
                )
        elif isinstance(event, events.ToolFailedEvent):
            key = (event.payload.step_id, event.payload.agent_id, event.payload.tool_name)
            idx = open_tools.pop(key, None)
            if idx is not None:
                prev_tool = tool_calls[idx]
                tool_calls[idx] = prev_tool.model_copy(
                    update={
                        "status": "failed",
                        "error": event.payload.error,
                        "metrics": event.payload.metrics,
                    }
                )
            else:
                tool_calls.append(
                    ReplayedToolCall(
                        sequence_number=event.sequence_number,
                        tool_name=event.payload.tool_name,
                        agent_id=event.payload.agent_id,
                        step_id=event.payload.step_id,
                        status="failed",
                        error=event.payload.error,
                        metrics=event.payload.metrics,
                    )
                )
        elif isinstance(event, events.RunCompletedEvent):
            status = RunStatus.COMPLETED
            terminal_event_type = event.event_type
            final_result = event.payload.final_result
            run_metrics = event.payload.metrics
        elif isinstance(event, events.RunFailedEvent):
            status = RunStatus.FAILED
            terminal_event_type = event.event_type
            error = event.payload.error
            run_metrics = event.payload.metrics
        elif isinstance(event, events.RunCancelledEvent):
            status = RunStatus.CANCELLED
            terminal_event_type = event.event_type
            cancel_reason = event.payload.reason

    is_terminal = terminal_event_type is not None
    if is_terminal:
        for sid in step_order:
            if steps_by_id[sid].status == "running":
                steps_by_id[sid] = steps_by_id[sid].model_copy(update={"status": "cancelled"})

    return ReplaySnapshot(
        run_id=run_id,
        service=service,
        user_input=user_input,
        plan_id=plan_id,
        status=status,
        event_count=len(active_events),
        last_sequence=active_events[-1].sequence_number if active_events else 0,
        terminal_event_type=terminal_event_type,
        is_terminal=is_terminal,
        events=active_events,
        messages=messages,
        steps=[steps_by_id[sid] for sid in step_order],
        tool_calls=tool_calls,
        final_result=final_result,
        error=error,
        cancel_reason=cancel_reason,
        metrics=run_metrics,
    )


def verify_trace_against_run(
    snapshot: ReplaySnapshot,
    *,
    expected_status: RunStatus,
    expected_last_sequence: int,
    expected_final_result: dict[str, JsonValue] | None = None,
    expected_error: dict[str, JsonValue] | None = None,
) -> None:
    """Verify that the replayed event log matches persisted RunRow terminal fields."""
    if snapshot.last_sequence != expected_last_sequence:
        raise TraceIntegrityError(
            f"Replayed last_sequence {snapshot.last_sequence} does not match persisted {expected_last_sequence}."
        )
    if snapshot.event_count > 0 and snapshot.status != expected_status:
        raise TraceIntegrityError(
            f"Replayed status '{snapshot.status.value}' does not match persisted '{expected_status.value}'."
        )
    if expected_status == RunStatus.COMPLETED and snapshot.final_result != expected_final_result:
        raise TraceIntegrityError("Replayed final_result does not match persisted RunRow.")
    if expected_status == RunStatus.FAILED:
        replayed_err = snapshot.error.model_dump(mode="json") if snapshot.error is not None else None
        if replayed_err != expected_error:
            raise TraceIntegrityError("Replayed error does not match persisted RunRow.")
