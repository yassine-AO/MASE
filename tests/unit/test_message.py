"""Unit tests for the Message contract."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.schemas.enums import MessageType
from backend.schemas.message import Message


def test_message_valid_creation_and_round_trip() -> None:
    run_id = uuid4()
    msg = Message(
        run_id=run_id,
        sender="brainstorm.ideator",
        recipient="brainstorm.critic",
        message_type=MessageType.TASK_RESULT,
        payload={"ideas": ["Idea 1", "Idea 2"]},
    )

    assert msg.run_id == run_id
    assert msg.timestamp.tzinfo == timezone.utc

    restored = Message.model_validate_json(msg.model_dump_json())
    assert restored == msg


def test_message_normalizes_aware_timestamp_to_utc() -> None:
    plus_two = timezone(timedelta(hours=2))
    aware_dt = datetime(2026, 12, 11, 12, 0, 0, tzinfo=plus_two)

    msg = Message(
        run_id=uuid4(),
        sender="orchestrator",
        message_type=MessageType.SYSTEM,
        timestamp=aware_dt,
    )

    assert msg.timestamp.tzinfo == timezone.utc
    assert msg.timestamp.hour == 10


def test_message_rejects_naive_timestamp() -> None:
    naive_dt = datetime(2026, 12, 11, 12, 0, 0)

    with pytest.raises(ValidationError, match="timezone-aware"):
        Message(
            run_id=uuid4(),
            sender="orchestrator",
            message_type=MessageType.SYSTEM,
            timestamp=naive_dt,
        )


def test_message_rejects_invalid_type_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        Message(
            run_id=uuid4(),
            sender="agent_a",
            message_type="not.a.valid.type",  # type: ignore[arg-type]
        )

    with pytest.raises(ValidationError):
        Message(
            run_id=uuid4(),
            sender="agent_a",
            message_type=MessageType.CRITIQUE,
            extra_field=123,  # type: ignore[call-arg]
        )


def test_message_json_payloads_and_whitespace_validation() -> None:
    msg = Message(
        run_id=uuid4(),
        sender="  agent_a  ",
        message_type=MessageType.TASK_RESULT,
        payload={"nested": [{"k": [1, 2.5, False, None]}]},
    )
    assert msg.sender == "agent_a"

    with pytest.raises(ValidationError):
        Message(
            run_id=uuid4(),
            sender="agent_a",
            message_type=MessageType.SYSTEM,
            payload={"bad": {1, 2, 3}},  # type: ignore[dict-item]
        )

    with pytest.raises(ValidationError):
        Message(
            run_id=uuid4(),
            sender="   ",
            message_type=MessageType.SYSTEM,
        )

    with pytest.raises(ValidationError):
        Message(
            run_id=uuid4(),
            sender="agent_a",
            recipient="\t\n",
            message_type=MessageType.SYSTEM,
        )
