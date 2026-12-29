"""Unit tests for pure zero-execution Trace Replay and integrity validation."""

from uuid import uuid4

import pytest

from backend.core.trace import TraceIntegrityError, replay_events, verify_trace_against_run
from backend.schemas import events
from backend.schemas.agent import ExecutionMetrics
from backend.schemas.enums import ErrorCode, MessageType, RunStatus, ServiceType
from backend.schemas.errors import ErrorResponse


def _sample_completed_trace():
    run_id = uuid4()
    m1 = ExecutionMetrics(duration_ms=10.0, model_name="mock-llm-v1", prompt_tokens=10, completion_tokens=5, total_tokens=15)
    msg_id = uuid4()
    return run_id, [
        events.RunCreatedEvent(
            run_id=run_id, sequence_number=1,
            payload=events.RunCreatedPayload(service=ServiceType.BRAINSTORM, user_input="Campus bike"),
        ),
        events.PlanSelectedEvent(
            run_id=run_id, sequence_number=2,
            payload=events.PlanSelectedPayload(plan_id="brainstorm.simple.v1", service=ServiceType.BRAINSTORM, step_count=2),
        ),
        events.RunStartedEvent(run_id=run_id, sequence_number=3, payload=events.RunStartedPayload(plan_id="brainstorm.simple.v1")),
        events.AgentStartedEvent(run_id=run_id, sequence_number=4, payload=events.AgentStartedPayload(agent_id="brainstorm.generator", step_id="generate")),
        events.AgentCompletedEvent(
            run_id=run_id, sequence_number=5,
            payload=events.AgentCompletedPayload(agent_id="brainstorm.generator", step_id="generate", output={"ideas": ["Bike"]}, metrics=m1),
        ),
        events.MessageSentEvent(
            run_id=run_id, sequence_number=6,
            payload=events.MessageSentPayload(message_id=msg_id, sender="brainstorm.generator", recipient="brainstorm.synthesizer", message_type=MessageType.TASK_RESULT, payload={"step_id": "generate", "output": {"ideas": ["Bike"]}}),
        ),
        events.AgentStartedEvent(run_id=run_id, sequence_number=7, payload=events.AgentStartedPayload(agent_id="brainstorm.synthesizer", step_id="synthesize")),
        events.AgentCompletedEvent(
            run_id=run_id, sequence_number=8,
            payload=events.AgentCompletedPayload(agent_id="brainstorm.synthesizer", step_id="synthesize", output={"summary": "Bike plan"}, metrics=m1),
        ),
        events.RunCompletedEvent(
            run_id=run_id, sequence_number=9,
            payload=events.RunCompletedPayload(final_result={"summary": "Bike plan"}, metrics=m1),
        ),
    ]


def test_replay_completed_trace_and_step_scrubbing():
    run_id, trace = _sample_completed_trace()
    full = replay_events(trace, expected_run_id=run_id)
    assert full.status == RunStatus.COMPLETED
    assert full.is_terminal is True
    assert full.last_sequence == 9
    assert full.final_result == {"summary": "Bike plan"}
    assert len(full.messages) == 1
    assert len(full.steps) == 2
    assert all(s.status == "completed" for s in full.steps)
    assert full.replayed_without_execution is True

    verify_trace_against_run(
        full,
        expected_status=RunStatus.COMPLETED,
        expected_last_sequence=9,
        expected_final_result={"summary": "Bike plan"},
    )

    mid = replay_events(trace, expected_run_id=run_id, up_to_sequence=6)
    assert mid.status == RunStatus.RUNNING
    assert mid.is_terminal is False
    assert mid.final_result is None
    assert len(mid.steps) == 1
    assert len(mid.messages) == 1


def test_replay_cancelled_and_failed_with_tools():
    run_id = uuid4()
    err = ErrorResponse(error_code=ErrorCode.TOOL_CALL_LIMIT_EXCEEDED, message="Too many tools", run_id=run_id, step_id="search", agent_id="research.search")
    failed_trace = [
        events.RunCreatedEvent(run_id=run_id, sequence_number=1, payload=events.RunCreatedPayload(service=ServiceType.RESEARCH, user_input="Compare L1")),
        events.RunStartedEvent(run_id=run_id, sequence_number=2, payload=events.RunStartedPayload()),
        events.AgentStartedEvent(run_id=run_id, sequence_number=3, payload=events.AgentStartedPayload(agent_id="research.search", step_id="search")),
        events.ToolCalledEvent(run_id=run_id, sequence_number=4, payload=events.ToolCalledPayload(tool_name="tavily", agent_id="research.search", step_id="search", arguments={"q": "L1"})),
        events.ToolFailedEvent(run_id=run_id, sequence_number=5, payload=events.ToolFailedPayload(tool_name="tavily", agent_id="research.search", step_id="search", error=err)),
        events.AgentFailedEvent(run_id=run_id, sequence_number=6, payload=events.AgentFailedPayload(agent_id="research.search", step_id="search", error=err)),
        events.RunFailedEvent(run_id=run_id, sequence_number=7, payload=events.RunFailedPayload(error=err)),
    ]
    failed_snap = replay_events(failed_trace)
    assert failed_snap.status == RunStatus.FAILED
    assert failed_snap.error == err
    assert len(failed_snap.tool_calls) == 1
    assert failed_snap.tool_calls[0].status == "failed"

    cancelled_trace = [
        events.RunCreatedEvent(run_id=run_id, sequence_number=1, payload=events.RunCreatedPayload(service=ServiceType.BRAINSTORM, user_input="Cancel")),
        events.RunStartedEvent(run_id=run_id, sequence_number=2, payload=events.RunStartedPayload()),
        events.AgentStartedEvent(run_id=run_id, sequence_number=3, payload=events.AgentStartedPayload(agent_id="brainstorm.generator", step_id="generate")),
        events.RunCancelledEvent(run_id=run_id, sequence_number=4, payload=events.RunCancelledPayload(reason="Server shutdown.")),
    ]
    cancelled_snap = replay_events(cancelled_trace)
    assert cancelled_snap.status == RunStatus.CANCELLED
    assert cancelled_snap.cancel_reason == "Server shutdown."
    assert cancelled_snap.steps[0].status == "cancelled"


def test_replay_rejects_gaps_duplicates_foreign_events_and_mid_terminal():
    run_id, trace = _sample_completed_trace()

    # Sequence gap
    with pytest.raises(TraceIntegrityError, match="Expected sequence_number 2"):
        replay_events([trace[0], trace[2]], expected_run_id=run_id)

    # Duplicate sequence
    with pytest.raises(TraceIntegrityError, match="Duplicate"):
        replay_events([trace[0], trace[0]], expected_run_id=run_id)

    # Foreign run_id
    with pytest.raises(TraceIntegrityError, match="belongs to run"):
        replay_events(trace, expected_run_id=uuid4())

    # Terminal event before end
    extra = events.AgentStartedEvent(
        run_id=run_id, sequence_number=10,
        payload=events.AgentStartedPayload(agent_id="brainstorm.generator", step_id="extra"),
    )
    with pytest.raises(TraceIntegrityError, match="before the end"):
        replay_events([*trace, extra], expected_run_id=run_id)
