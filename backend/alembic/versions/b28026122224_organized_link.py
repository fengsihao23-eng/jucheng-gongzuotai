"""来源与目标均通过业务端点重新授权，不复制原始数据。"""
from alembic import op
import sqlalchemy as sa

revision = "b28026122224"
down_revision = "a17026122223"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "organized_link",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("module", sa.String(48), nullable=False),
        sa.Column("source_key", sa.String(64), nullable=False, unique=True),
        sa.Column("source_version", sa.String(64), nullable=False),
        sa.Column("target_key", sa.String(64)),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("reviewer_id", sa.BigInteger, sa.ForeignKey("sys_user.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_organized_link_module", "organized_link", ["module"])
    op.create_index("ix_organized_link_target_key", "organized_link", ["target_key"])


def downgrade():
    op.drop_table("organized_link")
