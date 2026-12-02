"""Add the shared form fields to operations competitor records."""
import sqlalchemy as sa
from alembic import op

revision = "ed2261202f13"
down_revision = "da0261201f12"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("ops_competitor", sa.Column("school_name", sa.String(128), nullable=False, server_default=""))
    op.add_column("ops_competitor", sa.Column("signed_on", sa.Date()))
    op.add_column("ops_competitor", sa.Column("expires_on", sa.Date()))
    op.add_column("ops_competitor", sa.Column("latest_update", sa.Text(), nullable=False, server_default=""))
    op.create_check_constraint("ck_ops_competitor_contract_dates", "ops_competitor",
                               "signed_on IS NULL OR expires_on IS NULL OR expires_on >= signed_on")


def downgrade():
    op.drop_constraint("ck_ops_competitor_contract_dates", "ops_competitor", type_="check")
    for column in ("latest_update", "expires_on", "signed_on", "school_name"):
        op.drop_column("ops_competitor", column)
