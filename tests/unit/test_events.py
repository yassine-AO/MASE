"""Unit tests for typed event contracts and discriminated union validation."""

from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import ErrorCode, EventType, MessageType, ServiceType
from backend.schemas.errors import ErrorResponse
from backend.schemas.events import (
    AgentCompletedEvent,
    AgentCompletedPayload,
    AgentFailedEvent,
    AgentFailedPayload,
    AgentStartedEvent,
    AgentStartedPayload,
    MessageSentEvent,
    MessageSentPayload,
    PlanSelectedEvent,
    PlanSelectedPayload,
    RunCancelledEvent,
    RunCancelledPayload,
    RunCompletedEvent,
    RunCompletedPayload,
    RunCreatedEvent,
    RunCreatedPayload,
    RunFailedEvent,
    RunFailedPayload,
    RunStartedEvent,
    RunStartedPayload,
    ToolCalledEvent,
    ToolCalledPayload,
    ToolCompletedEvent,
    ToolCompletedPayload,
    ToolFailedEvent,
    ToolFailedPayload,
    TraceEventAdapter,
)


def test_all_event_types_serialize_and_deserialize_via_discriminated_union() -> None:
    run_id = uuid4()
    metrics = ExecutionMetrics(
        duration_ms=42.0,
        model_name="llama-3.3-70b-versatile",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        estimated_cost_usd=0.0002,
    )
    err = ErrorResponse(
        error_code=ErrorCode.AGENT_EXECUTION_FAILED,
        message="Step execution failed.",
        run_id=run_id,
        step_id="step_1",
        agent_id="brainstorm.ideator",
        retryable=True,
    )

    events = [
        RunCreatedEvent(
            run_id=run_id,
            sequence_number=0,
            payload=RunCreatedPayload(
                service=ServiceType.BRAINSTORM,
                user_input="Propose 5 ideas",
            ),
        ),
        RunStartedEvent(
            run_id=run_id,
            sequence_number=1,
            payload=RunStartedPayload(plan_id="brainstorm.standard"),
        ),
        PlanSelectedEvent(
            run_id=run_id,
            sequence_number=2,
            payload=PlanSelectedPayload(
                plan_id="brainstorm.standard",
                service=ServiceType.BRAINSTORM,
                step_count=3,
            ),
        ),
        AgentStartedEvent(
            run_id=run_id,
            sequence_number=3,
            payload=AgentStartedPayload(agent_id="brainstorm.ideator", step_id="step_1"),
        ),
        ToolCalledEvent(
            run_id=run_id,
            sequence_number=4,
            payload=ToolCalledPayload(
                tool_name="llm",
                agent_id="brainstorm.ideator",
                step_id="step_1",
                arguments={"temperature": 0.7},
            ),
        ),
        ToolCompletedEvent(
            run_id=run_id,
            sequence_number=5,
            payload=ToolCompletedPayload(
                tool_name="llm",
                agent_id="brainstorm.ideator",
                step_id="step_1",
                result={"text": "Generated 5 ideas"},
                metrics=metrics,
            ),
        ),
        ToolFailedEvent(
            run_id=run_id,
            sequence_number=6,
            payload=ToolFailedPayload(
                tool_name="web_search",
                agent_id="research.searcher",
                step_id="step_2",
                error=err,
            ),
        ),
        MessageSentEvent(
            run_id=run_id,
            sequence_number=7,
            payload=MessageSentPayload(
                message_id=uuid4(),
                sender="brainstorm.ideator",
                recipient="brainstorm.critic",
                message_type=MessageType.TASK_RESULT,
                payload={"ideas": ["Idea 1"]},
            ),
        ),
        AgentCompletedEvent(
            run_id=run_id,
            sequence_number=8,
            payload=AgentCompletedPayload(
                agent_id="brainstorm.ideator",
                step_id="step_1",
                output={"ideas": ["Idea 1"]},
                output_keys=["ideas"],
                metrics=metrics,
            ),
        ),
        AgentFailedEvent(
            run_id=run_id,
            sequence_number=9,
            payload=AgentFailedPayload(
                agent_id="brainstorm.critic",
                step_id="step_2",
                error=err,
            ),
        ),
        RunCompletedEvent(
            run_id=run_id,
            sequence_number=10,
            payload=RunCompletedPayload(final_result={"ideas": []}, metrics=metrics),
        ),
        RunFailedEvent(
            run_id=run_id,
            sequence_number=11,
            payload=RunFailedPayload(error=err, metrics=metrics),
        ),
        RunCancelledEvent(
            run_id=run_id,
            sequence_number=12,
            payload=RunCancelledPayload(reason="Cancelled by user"),
        ),
    ]

    for event in events:
        raw_json = event.model_dump_json()
        parsed = TraceEventAdapter.validate_json(raw_json)
        assert parsed == event
        assert type(parsed) is type(event)


def test_event_rejects_mismatched_payload() -> None:
    run_id = str(uuid4())

    # event_type is agent.started, but payload is for run.created
    mismatched = {
        "event_id": str(uuid4()),
        "run_id": run_id,
        "sequence_number": 1,
        "event_type": EventType.AGENT_STARTED.value,
        "payload": {
            "service": ServiceType.BRAINSTORM.value,
            "user_input": "Hello",
        },
    }

    with pytest.raises(ValidationError):
        TraceEventAdapter.validate_python(mismatched)


def test_event_rejects_unknown_event_type_and_naive_timestamp() -> None:
    with pytest.raises(ValidationError):
        TraceEventAdapter.validate_python(
            {
                "event_id": str(uuid4()),
                "run_id": str(uuid4()),
                "sequence_number": 0,
                "event_type": "unknown.event",
                "payload": {},
            }
        )

    with pytest.raises(ValidationError, match="timezone-aware"):
        RunCreatedEvent(
            run_id=uuid4(),
            sequence_number=0,
            timestamp=datetime(2026, 12, 11, 10, 0, 0),
            payload=RunCreatedPayload(
                service=ServiceType.BRAINSTORM,
                user_input="Test",
            ),
        )


def test_event_immutability_and_json_replay_payloads() -> None:
    ev = AgentCompletedEvent(
        run_id=uuid4(),
        sequence_number=3,
        payload=AgentCompletedPayload(
            agent_id="brainstorm.ideator",
            step_id="ideate",
            output={"ideas": ["Carpool pass"]},
            output_keys=["ideas"],
        ),
    )

    with pytest.raises(ValidationError):
        ev.sequence_number = 99  # type: ignore[misc]

    with pytest.raises(ValidationError):
        ev.payload.output = {"ideas": ["Tampered"]}  # type: ignore[misc]

    with pytest.raises(ValidationError):
        AgentCompletedPayload(
            agent_id="brainstorm.ideator",
            step_id="ideate",
            output={"bad": object()},  # type: ignore[dict-item]
        )

    with pytest.raises(ValidationError):
        AgentStartedPayload(agent_id="   ", step_id="ideate")
