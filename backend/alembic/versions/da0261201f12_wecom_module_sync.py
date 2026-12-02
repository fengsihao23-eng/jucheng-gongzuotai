"""Add module source bindings and retain their published and historical data."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "da0261201f12"
down_revision = "c9e261201f11"
branch_labels = None
depends_on = None


def timestamps():
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade():
    op.create_table(
        "wecom_sync_source", *timestamps(),
        sa.Column("module", sa.String(32), nullable=False),
        sa.Column("resource_key", sa.String(64), nullable=False),
        sa.Column("sheet_id", sa.String(200), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("location", JSONB(), nullable=False),
        sa.Column("reader_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("binding_id", sa.String(32), nullable=False),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("mapping", JSONB(), nullable=False),
        sa.Column("audience", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("interval_minutes", sa.Integer(), nullable=False),
        sa.Column("automatic", sa.Boolean(), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("module", "resource_key", "sheet_id"),
    )
    op.create_index("ix_wecom_sync_source_module", "wecom_sync_source", ["module"])
    op.create_index("ix_wecom_sync_source_due_at", "wecom_sync_source", ["due_at"])
    op.create_table(
        "wecom_sync_run", *timestamps(),
        sa.Column("source_id", sa.BigInteger(), sa.ForeignKey("wecom_sync_source.id"), nullable=False),
        sa.Column("config_revision", sa.Integer(), nullable=False),
        sa.Column("intent", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expected_revision", sa.String(64)),
        sa.Column("content_revision", sa.String(64)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("report", JSONB(), nullable=False),
        sa.Column("rows", JSONB(), nullable=False),
    )
    op.create_index("ix_wecom_sync_run_source_id", "wecom_sync_run", ["source_id"])
    op.create_index("ix_wecom_sync_run_status", "wecom_sync_run", ["status"])
    op.create_table(
        "wecom_sync_record", *timestamps(),
        sa.Column("source_id", sa.BigInteger(), sa.ForeignKey("wecom_sync_source.id"), nullable=False),
        sa.Column("last_run_id", sa.BigInteger(), sa.ForeignKey("wecom_sync_run.id"), nullable=False),
        sa.Column("mapping_revision", sa.Integer(), nullable=False),
        sa.Column("identity", sa.String(64), nullable=False),
        sa.Column("position", sa.String(200), nullable=False),
        sa.Column("values", JSONB(), nullable=False),
        sa.Column("links", JSONB(), nullable=False),
        sa.Column("present", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("source_id", "identity"),
    )
    op.create_index("ix_wecom_sync_record_source_id", "wecom_sync_record", ["source_id"])


def downgrade():
    op.drop_table("wecom_sync_record")
    op.drop_table("wecom_sync_run")
    op.drop_table("wecom_sync_source")
