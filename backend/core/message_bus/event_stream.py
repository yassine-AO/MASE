"""Ordered, replayable events scoped to a single asyncio run."""

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, ValidationError

from backend.schemas import events
from backend.schemas.enums import EventType

if TYPE_CHECKING:
    from backend.schemas.metrics import RunExecutionSummary

_PAYLOAD_TYPES = {
    events.RunCreatedPayload: EventType.RUN_CREATED,
    events.RunStartedPayload: EventType.RUN_STARTED,
    events.RunCompletedPayload: EventType.RUN_COMPLETED,
    events.RunFailedPayload: EventType.RUN_FAILED,
    events.RunCancelledPayload: EventType.RUN_CANCELLED,
    events.PlanSelectedPayload: EventType.PLAN_SELECTED,
    events.AgentStartedPayload: EventType.AGENT_STARTED,
    events.AgentCompletedPayload: EventType.AGENT_COMPLETED,
    events.AgentFailedPayload: EventType.AGENT_FAILED,
    events.MessageSentPayload: EventType.MESSAGE_SENT,
    events.ToolCalledPayload: EventType.TOOL_CALLED,
    events.ToolCompletedPayload: EventType.TOOL_COMPLETED,
    events.ToolFailedPayload: EventType.TOOL_FAILED,
}
_TERMINAL = {EventType.RUN_COMPLETED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}


class EventStream:
    """Share one stream per run among publishers on the same event loop."""

    def __init__(self, run_id: UUID) -> None:
        if not isinstance(run_id, UUID):
            raise TypeError("Expected a run UUID.")
        self._run_id = run_id
        self._history: list[bytes] = []
        self._changed = asyncio.Event()
        self._closed = False
        self._execution_summary: RunExecutionSummary | None = None

    @property
    def run_id(self) -> UUID:
        return self._run_id

    @property
    def execution_summary(self) -> "RunExecutionSummary | None":
        return self._execution_summary

    def attach_summary(self, summary: "RunExecutionSummary") -> None:
        """Attach the final run execution summary once the stream is closed."""
        if not self._closed:
            raise RuntimeError("Cannot attach summary before stream termination.")
        if summary.run_id != self._run_id:
            raise ValueError("Summary belongs to another run.")
        if self._execution_summary is not None:
            raise RuntimeError("Run execution summary has already been attached.")
        self._execution_summary = summary

    def publish(self, payload: BaseModel) -> events.TraceEvent:
        """Validate and append without yielding between numbering and publication."""
        if self._closed:
            raise RuntimeError("Run event stream is closed.")
        event_type = _PAYLOAD_TYPES.get(type(payload))
        if event_type is None:
            raise TypeError("Expected a typed trace event payload.")
        try:
            event = events.TraceEventAdapter.validate_python({
                "event_type": event_type,
                "run_id": self._run_id,
                "sequence_number": len(self._history) + 1,
                "payload": payload.model_dump(mode="python", warnings=False),
            })
        except (ValidationError, ValueError, TypeError):
            raise ValueError("Invalid trace event payload.") from None
        if isinstance(event, (events.RunFailedEvent, events.AgentFailedEvent, events.ToolFailedEvent)):
            if event.payload.error.run_id not in (None, self._run_id):
                raise ValueError("Error belongs to another run.")

        if isinstance(event, (events.ToolCalledEvent, events.ToolCompletedEvent, events.ToolFailedEvent)):
            from backend.core.orchestrator.budget import current_run_tracker

            tracker = current_run_tracker.get()
            if tracker is not None and tracker.run_id == self._run_id:
                if isinstance(event, events.ToolCalledEvent):
                    tracker.check_and_record_tool_call_sync(
                        event.payload.tool_name,
                        agent_id=event.payload.agent_id,
                        step_id=event.payload.step_id,
                    )
                else:
                    tracker.record_tool_outcome_sync(
                        success=isinstance(event, events.ToolCompletedEvent)
                    )

        self._history.append(events.TraceEventAdapter.dump_json(event))
        self._closed = event_type in _TERMINAL
        self._changed.set()
        self._changed.clear()
        return event

    def history(self) -> tuple[events.TraceEvent, ...]:
        """Return detached events, including independent nested JSON values."""
        return tuple(events.TraceEventAdapter.validate_json(raw) for raw in self._history)

    async def wait_for_publication(self) -> None:
        """Wake on the next event, including run termination."""
        if self._closed:
            raise EOFError("Run event stream is closed.")
        await self._changed.wait()

    async def subscribe(self) -> AsyncIterator[events.TraceEvent]:
        """Replay the current history, then follow new events until run termination."""
        index = 0
        while True:
            while index < len(self._history):
                event = events.TraceEventAdapter.validate_json(self._history[index])
                index += 1
                yield event
            if self._closed:
                return
            await self._changed.wait()
