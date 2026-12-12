"""Standardized inter-agent and system message schema."""

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from backend.schemas.enums import MessageType, NonEmptyStr, UtcDatetime, utc_now


class Message(BaseModel):
    """Structured message exchanged via the Message Bus."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    message_id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    sender: NonEmptyStr
    recipient: NonEmptyStr | None = None
    message_type: MessageType
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    timestamp: UtcDatetime = Field(default_factory=utc_now)
