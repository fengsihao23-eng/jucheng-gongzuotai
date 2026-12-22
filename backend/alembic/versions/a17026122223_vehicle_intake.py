"""车辆来源证据与待补充字段。保留原有车辆和审批记录。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a17026122223"
down_revision = "f1ee72212222"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("hr_vehicle_approval_link", sa.Column("keep_unassigned", sa.Boolean(),
                                                      nullable=False, server_default=sa.false()))
    op.add_column("hr_vehicle", sa.Column("intake_data", postgresql.JSONB(), nullable=True))
    op.alter_column("hr_vehicle", "keeper_id", nullable=True, existing_type=sa.BigInteger())
    op.alter_column("hr_vehicle", "odometer", nullable=True, existing_type=sa.Integer())


def downgrade():
    # Do not make up keepers or mileage to meet the old constraints.
    op.alter_column("hr_vehicle", "keeper_id", nullable=False, existing_type=sa.BigInteger())
    op.alter_column("hr_vehicle", "odometer", nullable=False, existing_type=sa.Integer())
    op.drop_column("hr_vehicle_approval_link", "keep_unassigned")
    op.drop_column("hr_vehicle", "intake_data")
