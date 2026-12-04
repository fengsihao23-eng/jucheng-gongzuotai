"""Normalize field definitions on arrears tables adopted from the test site."""
from alembic import op
import sqlalchemy as sa

revision = "b5e261204f15"
down_revision = "a4d261204f14"
branch_labels = None
depends_on = None

REQUIRED = {
    "arrears_ledger": ("operator", "school", "region", "group_name", "project_or_contract",
                       "amount", "bill_period", "overdue_days", "status", "values", "source_period"),
    "arrears_ledger_source": ("source_key", "config", "files", "summary"),
    "arrears_task": ("title", "subtitle", "operator", "source_url", "source_key", "sort_order"),
}


def upgrade():
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for name, required in REQUIRED.items():
        columns = {column["name"]: column for column in inspector.get_columns(name)}
        table = sa.table(name, *(sa.column(key) for key in required))
        for key in required:
            column = columns[key]
            if column["nullable"] and connection.scalar(
                sa.select(sa.literal(1)).select_from(table).where(table.c[key].is_(None)).limit(1)
            ):
                raise RuntimeError(f"{name}.{key} 存在缺失值，需核对原始记录")
            changes = {}
            if column["nullable"]:
                changes["nullable"] = False
            if column.get("default") is not None:
                changes["server_default"] = None
            if changes:
                op.alter_column(name, key, **changes)


def downgrade():
    # The prior application also expects these required fields. Keep the normalized definitions.
    pass
