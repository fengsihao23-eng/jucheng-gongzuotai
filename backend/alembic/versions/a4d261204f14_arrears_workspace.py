"""Attach the existing arrears snapshot and task schema to Alembic."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a4d261204f14"
down_revision = "ed2261202f13"
branch_labels = None
depends_on = None


def _metadata_columns():
    return (
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def _ensure(name, columns, *, indexes=(), unique=()):
    columns = (*_metadata_columns(), *columns)
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(name):
        existing = {column["name"] for column in inspector.get_columns(name)}
        if existing != {column.name for column in columns}:
            raise RuntimeError(f"现有 {name} 表的字段与欠费工作台版本不一致")
        if inspector.get_pk_constraint(name)["constrained_columns"] != ["id"]:
            raise RuntimeError(f"现有 {name} 表缺少预期的主键")
        present = {item["name"] for item in inspector.get_indexes(name)}
        for index, keys in indexes:
            if index not in present:
                op.create_index(index, name, keys)
        if unique and not any(item["column_names"] == list(unique) for item in inspector.get_unique_constraints(name)):
            op.create_unique_constraint("uq_arrears_ledger_source_source_key", name, unique)
        return
    constraints = (sa.UniqueConstraint(*unique),) if unique else ()
    op.create_table(name, *columns, *constraints)
    for index, keys in indexes:
        op.create_index(index, name, keys)


def upgrade():
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    _ensure("arrears_ledger", (
        sa.Column("operator", sa.String(16), nullable=False),
        sa.Column("school", sa.String(200), nullable=False),
        sa.Column("region", sa.String(80), nullable=False),
        sa.Column("group_name", sa.String(80), nullable=False),
        sa.Column("project_or_contract", sa.String(200), nullable=False),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("bill_period", sa.String(32), nullable=False),
        sa.Column("overdue_days", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("values", json_type, nullable=False),
        sa.Column("source_period", sa.String(32), nullable=False),
    ), indexes=(
        ("ix_al_op_region_group", ["operator", "region", "group_name"]),
        *((f"ix_arrears_ledger_{name}", [name]) for name in
          ("operator", "school", "region", "group_name", "status", "source_period")),
    ))
    _ensure("arrears_ledger_source", (
        sa.Column("source_key", sa.String(48), nullable=False),
        sa.Column("config", json_type, nullable=False),
        sa.Column("revision", sa.String(128)),
        sa.Column("active_file_id", sa.String(200)),
        sa.Column("active_period", sa.String(32)),
        sa.Column("active_file_name", sa.String(300)),
        sa.Column("files", json_type, nullable=False),
        sa.Column("summary", json_type, nullable=False),
        sa.Column("checked_at", sa.String(40)),
        sa.Column("synced_at", sa.String(40)),
        sa.Column("last_error", sa.Text()),
    ), unique=("source_key",))
    _ensure("arrears_task", (
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("subtitle", sa.String(200), nullable=False),
        sa.Column("operator", sa.String(16), nullable=False),
        sa.Column("source_url", sa.String(500), nullable=False),
        sa.Column("source_key", sa.String(48), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.false()),
    ), indexes=(
        ("ix_at_op_deleted", ["operator", "is_deleted"]),
        ("ix_arrears_task_operator", ["operator"]),
        ("ix_arrears_task_source_key", ["source_key"]),
    ))
    # Preserve existing test-site task snapshots and exclude them from the contract scheduler.
    op.execute(sa.text("""
        UPDATE contract_workbook
        SET config = config::jsonb || CAST(:settings AS jsonb)
        WHERE source_key ~ '^ar-[0-9a-f]{20}$'
          AND EXISTS (SELECT 1 FROM arrears_task WHERE source_key = contract_workbook.source_key)
    """).bindparams(settings='{"enabled":false,"arrears_only":true}'))


def downgrade():
    # Older application versions ignore the additive tables. Preserve saved tasks and snapshots.
    pass
