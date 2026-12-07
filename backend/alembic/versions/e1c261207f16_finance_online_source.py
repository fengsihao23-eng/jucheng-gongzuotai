"""Track the approved online origin and position of finance ledger entries."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e1c261207f16"
down_revision = "b5e261204f15"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "fin_ledger_online_source",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("docid", sa.String(200), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("legacy_filename", sa.String(255), nullable=False),
        sa.Column("reader_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("binding_id", sa.String(32), nullable=False),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("source_version", sa.String(64)),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("synced_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(500)),
        sa.Column("summary", JSONB(), nullable=False),
        sa.UniqueConstraint("kind", "docid"),
        sa.UniqueConstraint("kind", "legacy_filename"),
    )
    op.add_column("fin_ledger_entry", sa.Column("online_source_id", sa.BigInteger(), nullable=True))
    op.add_column("fin_ledger_entry", sa.Column("online_position", JSONB(), nullable=True))
    op.create_foreign_key("fk_fin_ledger_entry_online_source", "fin_ledger_entry", "fin_ledger_online_source",
                          ["online_source_id"], ["id"])
    op.create_index("ix_fin_ledger_entry_online_source_id", "fin_ledger_entry", ["online_source_id"])


def downgrade():
    op.drop_index("ix_fin_ledger_entry_online_source_id", table_name="fin_ledger_entry")
    op.drop_constraint("fk_fin_ledger_entry_online_source", "fin_ledger_entry", type_="foreignkey")
    op.drop_column("fin_ledger_entry", "online_position")
    op.drop_column("fin_ledger_entry", "online_source_id")
    op.drop_table("fin_ledger_online_source")
