"""Add the competitor project register and its append-only update history."""
import sqlalchemy as sa
from alembic import op

revision = "a7e261130f09"
down_revision = "f6e261127f08"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "mkt_competitor_project",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("school_name", sa.String(128), nullable=False),
        sa.Column("competitor_name", sa.String(128), nullable=False),
        sa.Column("signed_on", sa.Date()),
        sa.Column("expires_on", sa.Date()),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("signed_on IS NULL OR expires_on IS NULL OR expires_on >= signed_on",
                           name="ck_competitor_project_contract_dates"),
    )
    op.create_table(
        "mkt_competitor_update",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("project_id", sa.BigInteger(), sa.ForeignKey("mkt_competitor_project.id"), nullable=False),
        sa.Column("author_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_competitor_update_project_order", "mkt_competitor_update", ["project_id", "id"])


def downgrade():
    op.drop_table("mkt_competitor_update")
    op.drop_table("mkt_competitor_project")
