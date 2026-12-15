"""Delivery, trace consistency and run isolation for the in-memory bus."""

import asyncio
from uuid import uuid4

import pytest

from backend.core.message_bus import EventStream, MessageBus
from backend.schemas.enums import MessageType
from backend.schemas.events import MessageSentEvent, RunCancelledPayload, RunCompletedPayload
from backend.schemas.message import Message


def message(stream, recipient="synthesizer", kind=MessageType.TASK_RESULT):
    return Message(
        run_id=stream.run_id,
        sender="generator",
        recipient=recipient,
        message_type=kind,
        payload={"ideas": ["recycling"]},
    )


def run(coroutine):
    asyncio.run(asyncio.wait_for(coroutine, timeout=5))


@pytest.mark.parametrize("kind", list(MessageType))
def test_typed_delivery_and_trace(kind):
    stream = EventStream(uuid4())
    bus = MessageBus(stream, ["synthesizer", "critic"])
    sent = message(stream, kind=kind)
    bus.send(sent)
    stream.publish(RunCompletedPayload())

    async def check():
        assert await bus.receive("synthesizer") == sent
        for address in ("critic", "synthesizer"):
            with pytest.raises(EOFError):
                await bus.receive(address)

    run(check())
    trace, _ = stream.history()
    assert isinstance(trace, MessageSentEvent)
    assert trace.run_id == sent.run_id
    assert trace.payload.model_dump() == sent.model_dump(exclude={"run_id", "timestamp"})


def test_broadcast_is_detached_and_traced_once():
    stream = EventStream(uuid4())
    bus = MessageBus(stream, ["critic", "synthesizer"])
    sent = message(stream, recipient=None)
    bus.send(sent)
    sent.payload.clear()

    async def check():
        first = await bus.receive("critic")
        first.payload["ideas"].clear()
        second = await bus.receive("synthesizer")
        assert second.payload == {"ideas": ["recycling"]}

    run(check())
    trace, = stream.history()
    assert trace.payload.payload == {"ideas": ["recycling"]}
    assert trace.payload.recipient is None


def test_waiting_receivers_are_isolated_and_keep_fifo_order():
    async def check():
        first, second = EventStream(uuid4()), EventStream(uuid4())
        a, b = (MessageBus(s, ["synthesizer"]) for s in (first, second))
        reader = asyncio.create_task(b.receive("synthesizer"))
        await asyncio.sleep(0)
        one, two = message(first), message(first)
        a.send(one)
        a.send(two)
        await asyncio.sleep(0)
        assert not reader.done()
        other = message(second)
        b.send(other)
        assert await reader == other
        assert await a.receive("synthesizer") == one
        assert await a.receive("synthesizer") == two
        assert [e.payload.message_id for e in first.history()] == [one.message_id, two.message_id]

    run(check())


def test_rejected_sends_leave_no_trace_or_delivery():
    stream = EventStream(uuid4())
    bus = MessageBus(stream, ["synthesizer"])
    invalid = message(stream)
    invalid.payload["private"] = float("nan")
    with pytest.raises(ValueError, match="^Invalid message.$"):
        bus.send(invalid)
    with pytest.raises(ValueError, match="another run"):
        bus.send(message(EventStream(uuid4())))
    with pytest.raises(ValueError, match="Unknown"):
        bus.send(message(stream, "missing"))
    with pytest.raises(TypeError):
        bus.send({})
    assert stream.history() == ()
    stream.publish(RunCancelledPayload())
    with pytest.raises(RuntimeError, match="closed"):
        bus.send(message(stream))
    with pytest.raises(EOFError):
        run(bus.receive("synthesizer"))


def test_cancelled_reader_does_not_consume_and_closure_wakes_waiters():
    async def check():
        stream = EventStream(uuid4())
        bus = MessageBus(stream, ["synthesizer"])
        reader = asyncio.create_task(bus.receive("synthesizer"))
        await asyncio.sleep(0)
        reader.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reader
        sent = message(stream)
        bus.send(sent)
        assert await bus.receive("synthesizer") == sent
        reader = asyncio.create_task(bus.receive("synthesizer"))
        await asyncio.sleep(0)
        stream.publish(RunCancelledPayload())
        with pytest.raises(EOFError):
            await reader

    run(check())


@pytest.mark.parametrize("addresses", [[], [" "], [None], "critic"])
def test_invalid_addresses(addresses):
    with pytest.raises((TypeError, ValueError)):
        MessageBus(EventStream(uuid4()), addresses)
