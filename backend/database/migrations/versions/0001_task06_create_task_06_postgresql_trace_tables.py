"""Create Task 06 PostgreSQL trace tables.

Revision ID: 0001_task06
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_task06"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runs",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("service", sa.String(32), nullable=False),
        sa.Column("user_input", sa.Text(), nullable=False),
        sa.Column("plan_id", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("final_result", postgresql.JSONB(none_as_null=True)),
        sa.Column("error", postgresql.JSONB(none_as_null=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("metadata", postgresql.JSONB(), nullable=False),
        sa.Column("last_sequence", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "(status IN ('completed', 'failed', 'cancelled')) = (completed_at IS NOT NULL)"
            " AND (status <> 'pending' OR started_at IS NULL)"
            " AND (status NOT IN ('running', 'completed') OR started_at IS NOT NULL)"
            " AND (status = 'completed') = (final_result IS NOT NULL)"
            " AND (status = 'failed') = (error IS NOT NULL)",
            name="ck_runs_lifecycle",
        ),
        sa.CheckConstraint(
            "service IN ('brainstorm', 'research', 'document_analyzer')", name="ck_runs_service",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_runs_status",
        ),
        sa.CheckConstraint("last_sequence >= 0", name="ck_runs_last_sequence"),
        sa.CheckConstraint(
            "updated_at >= created_at AND (started_at IS NULL OR started_at >= created_at)"
            " AND (completed_at IS NULL OR completed_at >= coalesce(started_at, created_at))"
            " AND updated_at >= coalesce(completed_at, started_at, created_at)",
            name="ck_runs_timestamps",
        ),
    )
    op.create_index("ix_runs_created_at_run_id", "runs", ["created_at", "run_id"])
    op.create_table(
        "uploads",
        sa.Column("upload_id", sa.Uuid(), primary_key=True),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.String(64), nullable=False, unique=True),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size_bytes > 0", name="ck_uploads_size"),
    )
    op.create_table(
        "run_events",
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint("sequence_number > 0", name="ck_run_events_sequence"),
        sa.UniqueConstraint("run_id", "sequence_number", name="uq_run_events_run_sequence"),
    )
    op.create_table(
        "run_messages",
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("sender", sa.Text(), nullable=False),
        sa.Column("recipient", sa.Text()),
        sa.Column("message_type", sa.String(32), nullable=False),
        sa.Column("timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("run_id", "sequence_number", name="uq_run_messages_run_sequence"),
    )
    op.create_table(
        "run_metrics",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.run_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("step_id", sa.Text(), primary_key=True),
        sa.Column("agent_id", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(none_as_null=True)),
        sa.CheckConstraint("attempts > 0", name="ck_run_metrics_attempts"),
    )


def downgrade() -> None:
    op.drop_table("run_metrics")
    op.drop_table("run_messages")
    op.drop_table("run_events")
    op.drop_table("uploads")
    op.drop_index("ix_runs_created_at_run_id", table_name="runs")
    op.drop_table("runs")
