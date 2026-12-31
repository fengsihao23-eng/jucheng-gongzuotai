"""Keep platform timestamps separate from local patrol receipt times."""
from alembic import op
import sqlalchemy as sa

revision = "b7f661231e01"
down_revision = "f4c261231b04"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tech_hikvision_incident", sa.Column("platform_changed_at", sa.DateTime(timezone=True)))
    op.add_column("tech_hikvision_incident", sa.Column("platform_duration", sa.String(64)))


def downgrade():
    op.drop_column("tech_hikvision_incident", "platform_duration")
    op.drop_column("tech_hikvision_incident", "platform_changed_at")
