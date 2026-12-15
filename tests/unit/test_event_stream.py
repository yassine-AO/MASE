"""Ordered publication, replay and isolation for per-run streams."""

import asyncio
from uuid import uuid4

import pytest

from backend.core.message_bus import EventStream
from backend.schemas import events
from backend.schemas.enums import ErrorCode, EventType, MessageType, ServiceType
from backend.schemas.errors import ErrorResponse


def test_all_contracts_round_trip():
    error = ErrorResponse(error_code=ErrorCode.TIMEOUT_ERROR, message="Timeout")
    agent = {"agent_id": "brainstorm.generator", "step_id": "generate"}
    tool = dict(agent, tool_name="llm")
    payloads = [
        events.RunCreatedPayload(service=ServiceType.BRAINSTORM, user_input="Ideas"),
        events.RunStartedPayload(),
        events.PlanSelectedPayload(plan_id="simple", service=ServiceType.BRAINSTORM, step_count=2),
        events.AgentStartedPayload(**agent),
        events.AgentCompletedPayload(**agent, output={"ideas": ["A"]}),
        events.AgentFailedPayload(**agent, error=error),
        events.ToolCalledPayload(**tool),
        events.ToolCompletedPayload(**tool),
        events.ToolFailedPayload(**tool, error=error),
        events.MessageSentPayload(
            message_id=uuid4(), sender="generator", message_type=MessageType.TASK_RESULT
        ),
        events.RunCompletedPayload(),
        events.RunFailedPayload(error=error),
        events.RunCancelledPayload(),
    ]
    seen = set()
    for payload in payloads:
        stream = EventStream(uuid4())
        event = stream.publish(payload)
        assert event.payload == payload
        assert event.run_id == stream.run_id
        assert event.sequence_number == 1
        assert stream.history() == (event,)
        seen.add(event.event_type)
    assert seen == set(EventType)


def test_history_is_detached_from_producer_and_readers():
    stream = EventStream(uuid4())
    payload = events.AgentCompletedPayload(
        agent_id="generator", step_id="generate", output={"items": [["original"]]}
    )
    published = stream.publish(payload)
    payload.output["items"].clear()
    published.payload.output.clear()
    stream.history()[0].payload.output["items"][0].clear()
    assert stream.history()[0].payload.output == {"items": [["original"]]}


def test_invalid_publications_do_not_consume_sequence_numbers():
    stream = EventStream(uuid4())
    stream.publish(events.RunStartedPayload())
    with pytest.raises(TypeError):
        stream.publish({"event_type": "run.failed"})
    with pytest.raises(ValueError, match="another run"):
        stream.publish(events.RunFailedPayload(error=ErrorResponse(
            run_id=uuid4(), error_code=ErrorCode.INTERNAL_ERROR, message="Failure"
        )))
    invalid = events.AgentCompletedPayload(agent_id="generator", step_id="generate")
    invalid.output["private"] = float("nan")
    with pytest.raises(ValueError, match="^Invalid trace event payload.$"):
        stream.publish(invalid)
    assert stream.publish(events.RunCancelledPayload()).sequence_number == 2


def test_concurrent_publishers_and_independent_subscribers():
    async def exercise():
        stream = EventStream(uuid4())
        stream.publish(events.RunStartedPayload())

        async def follow():
            return [event async for event in stream.subscribe()]

        async def publish(index):
            await asyncio.sleep(0)
            stream.publish(events.AgentStartedPayload(agent_id="agent", step_id=str(index)))

        readers = [asyncio.create_task(follow()) for _ in range(2)]
        await asyncio.gather(*(publish(i) for i in range(50)))
        stream.publish(events.RunCompletedPayload())
        history = stream.history()
        for reader in readers:
            assert await reader == list(history)
        assert await follow() == list(history)
        assert [e.sequence_number for e in history] == list(range(1, 53))
        assert len({e.event_id for e in history}) == 52
        assert {e.payload.step_id for e in history[1:-1]} == {str(i) for i in range(50)}

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


@pytest.mark.parametrize("terminal", [
    events.RunCancelledPayload(),
    events.RunCompletedPayload(),
    events.RunFailedPayload(error=ErrorResponse(
        error_code=ErrorCode.INTERNAL_ERROR, message="Failure"
    )),
])
def test_terminal_event_closes_only_its_own_run(terminal):
    first, second = EventStream(uuid4()), EventStream(uuid4())
    first.publish(terminal)
    with pytest.raises(RuntimeError, match="closed"):
        first.publish(events.RunStartedPayload())
    assert second.history() == ()
    event = second.publish(events.RunStartedPayload())
    assert event.sequence_number == 1
    assert event.run_id != first.history()[0].run_id
