"""Store manual order and recovery status for Hikvision incidents."""
import sqlalchemy as sa
from alembic import op

revision = "d9f926122530"
down_revision = ("c8f926122530", "cb1c26271230")
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("tech_hikvision_incident", sa.Column("ordered_by_id", sa.BigInteger(), nullable=True))
    op.add_column("tech_hikvision_incident", sa.Column("ordered_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tech_hikvision_incident", sa.Column("recovery_confirmed_by_id", sa.BigInteger(), nullable=True))
    op.add_column("tech_hikvision_incident", sa.Column("recovery_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key("fk_hikvision_incident_ordered_by", "tech_hikvision_incident", "sys_user",
                          ["ordered_by_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_hikvision_incident_recovery_confirmed_by", "tech_hikvision_incident", "sys_user",
                          ["recovery_confirmed_by_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_hikvision_incident_recovery_confirmed_by", "tech_hikvision_incident", type_="foreignkey")
    op.drop_constraint("fk_hikvision_incident_ordered_by", "tech_hikvision_incident", type_="foreignkey")
    op.drop_column("tech_hikvision_incident", "recovery_confirmed_at")
    op.drop_column("tech_hikvision_incident", "recovery_confirmed_by_id")
    op.drop_column("tech_hikvision_incident", "ordered_at")
    op.drop_column("tech_hikvision_incident", "ordered_by_id")
