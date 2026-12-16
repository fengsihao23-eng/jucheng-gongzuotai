"""Report-local finance entries and exclusions. Existing ledgers are unchanged."""
import sqlalchemy as sa
from alembic import op

revision = "e6f261216f21"
down_revision = "e5f261212f20"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fin_operating_amount",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("project_key", sa.String(80), nullable=False),
        sa.Column("entry_key", sa.String(80), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("entry_date", sa.Date, nullable=False),
        sa.Column("metric", sa.String(24), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("note", sa.String(200), nullable=False),
        sa.Column("file_sha256", sa.String(64)),
        sa.Column("operator_id", sa.BigInteger, sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_key", "entry_key", name="uq_fin_operating_amount"),
        sa.CheckConstraint("kind IN ('manual', 'upload', 'exclude', 'assignment')", name="ck_fin_operating_kind"),
    )
    op.create_index("uq_fin_operating_assignment", "fin_operating_amount", ["entry_key"],
                    unique=True, postgresql_where=sa.text("kind = 'assignment'"))


def downgrade():
    op.drop_table("fin_operating_amount")
