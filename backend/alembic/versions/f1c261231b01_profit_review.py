"""Profit table placement and monthly finance reconciliation history."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "f1c261231b01"
down_revision = "e1a9c4b82f01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("fin_profit_position",
        sa.Column("project_code", sa.String(32), primary_key=True),
        sa.Column("members", JSONB(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("period", sa.String(10), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("operator_id", sa.BigInteger(), sa.ForeignKey("sys_user.id")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('active','archived','removed')", name="ck_fin_profit_state"))
    op.create_table("fin_operating_review",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("project_key", sa.String(80), nullable=False),
        sa.Column("period", sa.String(7), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("adjustments", JSONB(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("note", sa.String(300), nullable=False),
        sa.Column("operator_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("project_key", "period", "revision", name="uq_fin_review_version"))


def downgrade():
    op.drop_table("fin_operating_review")
    op.drop_table("fin_profit_position")
