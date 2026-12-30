"""Expand meeting_record for whiteboard, review workflow, multi-module archiving and Anarlog sync."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e1a9c4b82f01"
down_revision = "d9f926122530"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("meeting_record", sa.Column("review_status", sa.String(24), nullable=False, server_default="draft"))
    op.add_column("meeting_record", sa.Column("reviewer_id", sa.BigInteger(), nullable=True))
    op.add_column("meeting_record", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("meeting_record", sa.Column("review_note", sa.Text(), nullable=False, server_default=""))
    op.add_column("meeting_record", sa.Column("review_logs", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("decisions", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("risks", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("keywords", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("transcript_segments", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("whiteboard", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("meeting_record", sa.Column("archive_records", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")))
    op.add_column("meeting_record", sa.Column("external_key", sa.String(128), nullable=True))

    op.create_foreign_key(
        "fk_meeting_record_reviewer_id",
        "meeting_record",
        "sys_user",
        ["reviewer_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_meeting_record_review_status", "meeting_record", ["review_status"])
    op.create_index("ix_meeting_record_external_key", "meeting_record", ["external_key"])


def downgrade():
    op.drop_index("ix_meeting_record_external_key", table_name="meeting_record")
    op.drop_index("ix_meeting_record_review_status", table_name="meeting_record")
    op.drop_constraint("fk_meeting_record_reviewer_id", "meeting_record", type_="foreignkey")
    for col in (
        "external_key",
        "archive_records",
        "whiteboard",
        "transcript_segments",
        "keywords",
        "risks",
        "decisions",
        "review_logs",
        "review_note",
        "reviewed_at",
        "reviewer_id",
        "review_status",
    ):
        op.drop_column("meeting_record", col)
