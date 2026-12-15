"""Typed FIFO mailboxes sharing one run's event stream."""

from collections import deque
from collections.abc import Iterable

from backend.core.message_bus.event_stream import EventStream
from backend.schemas.events import MessageSentPayload
from backend.schemas.message import Message


class MessageBus:
    """One bus per run, used by asyncio tasks on the stream's event loop.

    Configure recipient addresses before execution. A missing recipient means
    broadcast to every configured address, including the sender if registered.
    """

    def __init__(self, stream: EventStream, recipients: Iterable[str]) -> None:
        if isinstance(recipients, str):
            raise TypeError("Expected a collection of recipient addresses.")
        self._stream = stream
        self._inboxes: dict[str, deque[str]] = {}
        for address in recipients:
            if not isinstance(address, str) or not address.strip():
                raise ValueError("Invalid recipient address.")
            self._inboxes.setdefault(address.strip(), deque())
        if not self._inboxes:
            raise ValueError("At least one recipient is required.")

    def _inbox(self, recipient: str) -> deque[str]:
        if not isinstance(recipient, str) or recipient.strip() not in self._inboxes:
            raise ValueError("Unknown message recipient.")
        return self._inboxes[recipient.strip()]

    def send(self, message: Message) -> None:
        """Trace once and enqueue without yielding. Rejected sends leave no delivery."""
        if not isinstance(message, Message):
            raise TypeError("Expected a Message.")
        try:
            # Mutable Pydantic instances may have changed since construction.
            validated = Message.model_validate(message.model_dump(warnings=False))
        except (ValueError, TypeError):
            raise ValueError("Invalid message.") from None
        if validated.run_id != self._stream.run_id:
            raise ValueError("Message belongs to another run.")

        targets = (
            self._inboxes.values()
            if validated.recipient is None
            else (self._inbox(validated.recipient),)
        )
        raw = validated.model_dump_json()
        self._stream.publish(MessageSentPayload(
            message_id=validated.message_id,
            sender=validated.sender,
            recipient=validated.recipient,
            message_type=validated.message_type,
            payload=validated.payload,
        ))
        for inbox in targets:
            inbox.append(raw)

    async def receive(self, recipient: str) -> Message:
        """Consume one message in order. A closed and drained inbox raises EOFError."""
        inbox = self._inbox(recipient)
        while not inbox:
            await self._stream.wait_for_publication()
        return Message.model_validate_json(inbox.popleft())
