"""资料导入审批策略、部门间按文档版本授权。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "c38126122325"
down_revision = "b28026122224"
branch_labels = None
depends_on = None


def common():
    return [
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade():
    op.create_table("kb_import_policy", *common(), sa.CheckConstraint("id = 1"),
                    sa.Column("enabled", sa.Boolean(), nullable=False),
                    sa.Column("changed_by", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False))
    op.create_table("kb_share_request", *common(),
                    sa.Column("requester_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
                    sa.Column("recipient_id", sa.BigInteger(), sa.ForeignKey("sys_user.id"), nullable=False),
                    sa.Column("requester_department", sa.BigInteger(), sa.ForeignKey("sys_department.id"), nullable=False),
                    sa.Column("owner_department", sa.BigInteger(), sa.ForeignKey("sys_department.id"), nullable=False),
                    sa.Column("state", sa.String(16), nullable=False),
                    sa.Column("assistant", sa.Boolean(), nullable=False),
                    sa.Column("kb_share_payload", JSONB(), nullable=False),
                    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
                    sa.CheckConstraint("requester_id <> recipient_id AND owner_department <> requester_department"))
    op.create_index("ix_kb_requester_state", "kb_share_request", ["requester_id", "state"])
    op.create_index("ix_kb_recipient_state", "kb_share_request", ["recipient_id", "state"])


def downgrade():
    op.drop_table("kb_share_request")
    op.drop_table("kb_import_policy")
