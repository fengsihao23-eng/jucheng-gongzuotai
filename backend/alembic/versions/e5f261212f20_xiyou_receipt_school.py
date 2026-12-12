"""Record the school name from Xiyou exports on daily receipts."""

import sqlalchemy as sa
from alembic import op

revision = "e5f261212f20"
down_revision = "e4f261211f19"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ops_daily_receipt", sa.Column("school_name", sa.String(200), nullable=True))


def downgrade():
    op.drop_column("ops_daily_receipt", "school_name")
