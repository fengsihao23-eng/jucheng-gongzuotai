"""海康巡检 Windows 接入授权和防重状态。"""
from alembic import op
import sqlalchemy as sa

revision = "e59226122527"
down_revision = "d48226122526"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tech_hikvision_collector",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.CheckConstraint("id = 1"),
        sa.Column("pairing_token_hash", sa.String(64)),
        sa.Column("pairing_expires_at", sa.DateTime(timezone=True)),
        sa.Column("collector_token_hash", sa.String(64)),
        sa.Column("installation_id", sa.String(64)),
        sa.Column("computer", sa.String(80)),
        sa.Column("paired_at", sa.DateTime(timezone=True)),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("last_captured_at", sa.DateTime(timezone=True)),
        sa.Column("last_sequence", sa.BigInteger(), server_default="0", nullable=False),
    )


def downgrade():
    op.drop_table("tech_hikvision_collector")
