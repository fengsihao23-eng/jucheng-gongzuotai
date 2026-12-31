"""Password-confirmed corrections to collection projects, kept outside the source snapshot."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "f4c261231b04"
down_revision = "f3c261231b03"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("workbook_collection_edit",
        sa.Column("workbook_id", sa.BigInteger(), sa.ForeignKey("contract_workbook.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("row_key", sa.String(64), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("changes", JSONB(), nullable=False),
        sa.Column("original", JSONB(), nullable=False),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    op.drop_table("workbook_collection_edit")
