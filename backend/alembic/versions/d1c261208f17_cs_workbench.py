"""客服部工作模块：新建 4 张表（日常咨询记录 / 数据来源 / 校付通咨询 / 客服绩效月度结果）。

只新增表，不修改、不删除任何已有的表。写法参照 a4d261204f14_arrears_workspace.py：
先检查表是否已存在，不存在才创建。
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d1c261208f17"
down_revision = "e1c261207f16"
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
            raise RuntimeError(f"现有 {name} 表的字段与客服工作台版本不一致")
        if inspector.get_pk_constraint(name)["constrained_columns"] != ["id"]:
            raise RuntimeError(f"现有 {name} 表缺少预期的主键")
        present = {item["name"] for item in inspector.get_indexes(name)}
        for index, keys in indexes:
            if index not in present:
                op.create_index(index, name, keys)
        return
    constraints = (sa.UniqueConstraint(*unique),) if unique else ()
    op.create_table(name, *columns, *constraints)
    for index, keys in indexes:
        op.create_index(index, name, keys)


def upgrade():
    _ensure("cs_consult_record", (
        sa.Column("year", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("customer_name", sa.String(100), nullable=False, server_default=""),
        sa.Column("source_text", sa.String(200), nullable=False, server_default=""),
        sa.Column("source_prefix", sa.String(60), nullable=False, server_default=""),
        sa.Column("project_name", sa.String(100), nullable=False, server_default=""),
        sa.Column("problem_type", sa.String(60), nullable=False, server_default=""),
        sa.Column("filled_at", sa.DateTime(timezone=True)),
        sa.Column("filled_raw", sa.String(40), nullable=False, server_default=""),
        sa.Column("description", sa.Text()),
        sa.Column("owner_name", sa.String(60), nullable=False, server_default=""),
        sa.Column("progress", sa.String(30), nullable=False, server_default=""),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sheet_name", sa.String(40), nullable=False, server_default=""),
        sa.Column("source_row", sa.Integer(), nullable=False, server_default="0"),
    ), indexes=(
        ("ix_csr_year_filled", ["year", "filled_at"]),
        ("ix_csr_owner", ["owner_name"]),
        ("ix_csr_project", ["project_name"]),
        ("ix_csr_resolved", ["resolved"]),
    ))
    _ensure("cs_consult_source", (
        sa.Column("source_key", sa.String(48), nullable=False),
        sa.Column("config", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("revision", sa.String(128)),
        sa.Column("sheet_name", sa.String(40)),
        sa.Column("data_year", sa.Integer()),
        sa.Column("summary", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("synced_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
    ), unique=("source_key",))
    _ensure("cs_xft_consult", (
        sa.Column("year", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("complaint_type", sa.String(40), nullable=False, server_default=""),
        sa.Column("customer_account", sa.String(64), nullable=False, server_default=""),
        sa.Column("order_amount", sa.Numeric(14, 2)),
        sa.Column("problem_type", sa.String(60), nullable=False, server_default=""),
        sa.Column("description", sa.Text()),
        sa.Column("contact", sa.String(40), nullable=False, server_default=""),
        sa.Column("complaint_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("escalated", sa.String(10), nullable=False, server_default=""),
        sa.Column("created_on", sa.DateTime(timezone=True)),
        sa.Column("created_raw", sa.String(40), nullable=False, server_default=""),
        sa.Column("handled_on", sa.DateTime(timezone=True)),
        sa.Column("channel", sa.String(40), nullable=False, server_default=""),
        sa.Column("status", sa.String(30), nullable=False, server_default=""),
        sa.Column("resolved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("sheet_name", sa.String(40), nullable=False, server_default=""),
        sa.Column("source_row", sa.Integer(), nullable=False, server_default="0"),
    ), indexes=(
        ("ix_cxft_year_created", ["year", "created_on"]),
        ("ix_cxft_created", ["created_on"]),
        ("ix_cxft_resolved", ["resolved"]),
    ))
    _ensure("cs_performance_monthly", (
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("agent_name", sa.String(60), nullable=False),
        sa.Column("dept_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agent_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dept_avg", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("handled", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resolved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("resolve_rate", sa.Numeric(10, 6), nullable=False, server_default="0"),
        sa.Column("volume_score", sa.Numeric(6, 1), nullable=False, server_default="0"),
        sa.Column("resolve_score", sa.Numeric(6, 1), nullable=False, server_default="0"),
        sa.Column("score", sa.Numeric(6, 1), nullable=False, server_default="0"),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
    ), indexes=(
        ("ix_cs_perf_year_month", ["year", "month"]),
    ), unique=("year", "month", "agent_name"))


def downgrade():
    # Older application versions ignore the additive tables.
    pass
