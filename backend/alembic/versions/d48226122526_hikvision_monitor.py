"""海康巡检结果、历史事件和企微通知名单。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "d48226122526"
down_revision = "c38126122325"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tech_hikvision_feed",
        sa.Column("kind", sa.String(16), primary_key=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("succeeded_at", sa.DateTime(timezone=True)),
        sa.Column("total", sa.Integer()),
        sa.Column("offline", sa.Integer()),
        sa.Column("unknown", sa.Integer()),
        sa.Column("error", sa.String(240)),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("records", JSONB(), nullable=False),
    )
    op.create_table(
        "tech_hikvision_incident",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("asset_code", sa.String(160), nullable=False),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("region", sa.String(400), nullable=False),
        sa.Column("ip", sa.String(100), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_offline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("platform_at", sa.DateTime(timezone=True)),
        sa.Column("recovered_at", sa.DateTime(timezone=True)),
        sa.Column("initial", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_hikvision_open_incident", "tech_hikvision_incident", ["kind", "asset_code"],
                    unique=True, postgresql_where=sa.text("recovered_at IS NULL"))
    op.create_index("ix_hikvision_found_at", "tech_hikvision_incident", ["found_at"])
    op.create_table(
        "tech_hikvision_participant",
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("sys_user.id", ondelete="CASCADE"), primary_key=True),
    )


def downgrade():
    op.drop_table("tech_hikvision_participant")
    op.drop_table("tech_hikvision_incident")
    op.drop_table("tech_hikvision_feed")
