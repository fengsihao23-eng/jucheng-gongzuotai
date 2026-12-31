"""Reviewed approval links and report-only replica sources."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "f3c261231b03"
down_revision = "f2c261231b02"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("fin_profit_approval",
        sa.Column("line_key", sa.String(64), primary_key=True),
        sa.Column("sp_no", sa.String(64), sa.ForeignKey("sync_wecom_approval.sp_no"), nullable=False),
        sa.Column("project_code", sa.String(32), sa.ForeignKey("biz_project.project_code"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_table("fin_profit_mirror",
        sa.Column("project_key", sa.String(80), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False))


def downgrade():
    op.drop_table("fin_profit_mirror")
    op.drop_table("fin_profit_approval")
