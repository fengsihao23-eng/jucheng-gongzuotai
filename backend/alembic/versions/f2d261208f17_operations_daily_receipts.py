"""Store daily operations receipts with their original workbook positions."""

import sqlalchemy as sa
from alembic import op

revision = "f2d261208f17"
down_revision = "e1c261207f16"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ops_daily_receipt",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("project_id", sa.BigInteger(), sa.ForeignKey("ops_project.id"), nullable=False),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(16, 2), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("sheet_id", sa.String(200), nullable=False),
        sa.Column("sheet_name", sa.String(200), nullable=False),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("project_label", sa.String(500), nullable=False),
        sa.Column("memo", sa.String(1000), nullable=False),
        sa.UniqueConstraint("source", "sheet_id", "fingerprint", name="uq_ops_daily_receipt_source_row"),
    )
    op.create_index("ix_ops_daily_receipt_project_date", "ops_daily_receipt", ["project_id", "received_on"])


def downgrade():
    op.drop_table("ops_daily_receipt")
