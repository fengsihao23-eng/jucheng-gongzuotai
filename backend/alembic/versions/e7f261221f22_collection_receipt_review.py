"""Retain decisions about monthly collection evidence."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e7f261221f22"
down_revision = "e6f261216f21"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workbook_collection_receipt_review",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("workbook_id", sa.BigInteger, sa.ForeignKey("contract_workbook.id", ondelete="CASCADE"), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("issue_key", sa.String(64), nullable=False),
        sa.Column("source_revision", sa.String(64), nullable=False),
        sa.Column("author_id", sa.BigInteger, sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("evidence", postgresql.JSONB, nullable=False),
        sa.Column("payments", postgresql.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_collection_receipt_review_period", "workbook_collection_receipt_review",
                    ["workbook_id", "period", "id"])


def downgrade():
    op.drop_table("workbook_collection_receipt_review")
