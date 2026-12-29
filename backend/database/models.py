"""PostgreSQL trace and upload tables."""

from datetime import datetime
from uuid import UUID

from pgvector.sqlalchemy import Vector
from pydantic import JsonValue
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class RunRow(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "service IN ('brainstorm', 'research', 'document_analyzer')", name="ck_runs_service"
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_runs_status",
        ),
        CheckConstraint(
            "(status IN ('completed', 'failed', 'cancelled')) = (completed_at IS NOT NULL)"
            " AND (status <> 'pending' OR started_at IS NULL)"
            " AND (status NOT IN ('running', 'completed') OR started_at IS NOT NULL)"
            " AND (status = 'completed') = (final_result IS NOT NULL)"
            " AND (status = 'failed') = (error IS NOT NULL)",
            name="ck_runs_lifecycle",
        ),
        CheckConstraint(
            "updated_at >= created_at AND (started_at IS NULL OR started_at >= created_at)"
            " AND (completed_at IS NULL OR completed_at >= coalesce(started_at, created_at))"
            " AND updated_at >= coalesce(completed_at, started_at, created_at)",
            name="ck_runs_timestamps",
        ),
        CheckConstraint("last_sequence >= 0", name="ck_runs_last_sequence"),
        Index("ix_runs_created_at_run_id", "created_at", "run_id"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    service: Mapped[str] = mapped_column(String(32))
    user_input: Mapped[str] = mapped_column(Text)
    plan_id: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))
    final_result: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_metadata: Mapped[dict[str, JsonValue]] = mapped_column("metadata", JSONB)
    execution_policy: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    execution_summary: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    last_sequence: Mapped[int]


class EventRow(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence_number", name="uq_run_events_run_sequence"),
        CheckConstraint("sequence_number > 0", name="ck_run_events_sequence"),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"))
    sequence_number: Mapped[int]
    event_type: Mapped[str] = mapped_column(String(32))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)


class MessageRow(Base):
    __tablename__ = "run_messages"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence_number", name="uq_run_messages_run_sequence"),
    )

    message_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"))
    sequence_number: Mapped[int]
    sender: Mapped[str] = mapped_column(Text)
    recipient: Mapped[str | None] = mapped_column(Text)
    message_type: Mapped[str] = mapped_column(String(32))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, JsonValue]] = mapped_column(JSONB)


class MetricRow(Base):
    __tablename__ = "run_metrics"
    __table_args__ = (CheckConstraint("attempts > 0", name="ck_run_metrics_attempts"),)

    run_id: Mapped[UUID] = mapped_column(ForeignKey("runs.run_id", ondelete="CASCADE"), primary_key=True)
    step_id: Mapped[str] = mapped_column(Text, primary_key=True)
    agent_id: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int]
    metrics: Mapped[dict[str, JsonValue] | None] = mapped_column(JSONB(none_as_null=True))
    attempt_history: Mapped[list[dict[str, JsonValue]] | None] = mapped_column(JSONB(none_as_null=True))


class UploadRow(Base):
    __tablename__ = "uploads"
    page_count: Mapped[int | None]
    __table_args__ = (CheckConstraint("size_bytes > 0", name="ck_uploads_size"),)

    upload_id: Mapped[UUID] = mapped_column(primary_key=True)
    original_name: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(64), unique=True)
    mime_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DocumentChunk(Base):
    __tablename__ = "document_chunks"

    upload_id: Mapped[UUID] = mapped_column(ForeignKey("uploads.upload_id", ondelete="CASCADE"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(primary_key=True)
    page: Mapped[int]
    passage: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(384))
