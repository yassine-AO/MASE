"""Persist execution policy, run execution summary, and attempt history.

Revision ID: 0003_task10_limits
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_task10_limits"
down_revision = "0002_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column("execution_policy", postgresql.JSONB(none_as_null=True), nullable=True),
    )
    op.add_column(
        "runs",
        sa.Column("execution_summary", postgresql.JSONB(none_as_null=True), nullable=True),
    )
    op.add_column(
        "run_metrics",
        sa.Column("attempt_history", postgresql.JSONB(none_as_null=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("run_metrics", "attempt_history")
    op.drop_column("runs", "execution_summary")
    op.drop_column("runs", "execution_policy")
