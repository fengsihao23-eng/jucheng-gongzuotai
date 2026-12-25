"""Filter Hikvision patrol by the school workbook's installation result."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "f60426122528"
down_revision = "e59226122527"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tech_hikvision_school_scope",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.String(512), nullable=False),
        sa.Column("file_name", sa.String(300), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("installed", sa.Integer(), nullable=False),
        sa.Column("identities", JSONB, nullable=False),
        sa.CheckConstraint("id = 1"),
    )
    op.add_column("tech_hikvision_incident", sa.Column(
        "in_scope", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("tech_hikvision_incident", "in_scope")
    op.drop_table("tech_hikvision_school_scope")
