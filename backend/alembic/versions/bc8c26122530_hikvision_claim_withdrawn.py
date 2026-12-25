"""Keep withdrawal state on Hikvision incident claims."""
import sqlalchemy as sa
from alembic import op

revision = "bc8c26122530"
down_revision = "a71526122529"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tech_hikvision_incident", sa.Column("claim_withdrawn_at", sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column("tech_hikvision_incident", "claim_withdrawn_at")
