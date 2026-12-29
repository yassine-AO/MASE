"""Persist page-aware E5 passages per upload."""
from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision = "0002_documents"
down_revision = "0001_task06"


def upgrade():
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column("uploads", sa.Column("page_count", sa.Integer()))
    op.create_table(
        "document_chunks",
        sa.Column("upload_id", sa.Uuid(), sa.ForeignKey("uploads.upload_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("passage", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=False),
    )


def downgrade():
    op.drop_table("document_chunks")
    op.drop_column("uploads", "page_count")
