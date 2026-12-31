"""Remember which fallback payments a manual equipment adjustment was based on."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "f2c261231b02"
down_revision = "f1c261231b01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("fin_operating_review", sa.Column("equipment_basis", JSONB(), nullable=True))


def downgrade():
    op.drop_column("fin_operating_review", "equipment_basis")
