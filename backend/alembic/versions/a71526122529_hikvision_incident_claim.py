"""Track manual claims on individual Hikvision incidents."""
import sqlalchemy as sa
from alembic import op

revision = "a71526122529"
down_revision = "f60426122528"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tech_hikvision_incident", sa.Column("claimed_by_id", sa.BigInteger(), nullable=True))
    op.add_column("tech_hikvision_incident", sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key("fk_hikvision_incident_claimed_by", "tech_hikvision_incident", "sys_user",
                          ["claimed_by_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_hikvision_incident_claimed_by", "tech_hikvision_incident", type_="foreignkey")
    op.drop_column("tech_hikvision_incident", "claimed_at")
    op.drop_column("tech_hikvision_incident", "claimed_by_id")
