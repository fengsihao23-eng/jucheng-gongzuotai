"""Add the shared workbench meeting library."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "cb1c26271230"
down_revision = "c8f926122530"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "meeting_record",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source", sa.String(24), nullable=False, server_default="workbench"),
        sa.Column("status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="company"),
        sa.Column("department_ids", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("member_ids", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("audio_file_id", sa.BigInteger(), sa.ForeignKey("sys_file.id")),
        sa.Column("transcript", sa.Text(), nullable=False, server_default=""),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("action_items", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("metadata_json", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
    )
    op.create_index("ix_meeting_record_owner", "meeting_record", ["owner_id"])
    op.create_index("ix_meeting_record_started_at", "meeting_record", ["started_at"])


def downgrade():
    op.drop_index("ix_meeting_record_started_at", table_name="meeting_record")
    op.drop_index("ix_meeting_record_owner", table_name="meeting_record")
    op.drop_table("meeting_record")
