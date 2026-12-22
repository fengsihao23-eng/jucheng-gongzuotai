"""车辆、人事行车记录和审批关联。已有企微审批保留在来源表。"""
import sqlalchemy as sa
from alembic import op

revision = "f1ee72212222"
down_revision = "e7f261221f22"
branch_labels = None
depends_on = None


def _common():
    return [
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade():
    op.create_table(
        "hr_vehicle", *_common(),
        sa.Column("plate", sa.String(16), unique=True, nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("keeper_id", sa.BigInteger, sa.ForeignKey("sys_user.id"), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False),
        sa.Column("insurance_due", sa.Date), sa.Column("inspection_due", sa.Date),
        sa.Column("service_due", sa.Date), sa.Column("next_service_km", sa.Integer),
        sa.Column("odometer", sa.Integer, nullable=False),
        sa.Column("remind_days", sa.Integer, nullable=False),
        sa.Column("remind_km", sa.Integer, nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        sa.CheckConstraint("odometer >= 0 AND remind_km >= 0 AND remind_days >= 0"))
    op.create_index("ix_hr_vehicle_keeper_id", "hr_vehicle", ["keeper_id"])
    op.create_table(
        "hr_vehicle_event", *_common(),
        sa.Column("vehicle_id", sa.BigInteger, sa.ForeignKey("hr_vehicle.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("occurred_on", sa.Date, nullable=False),
        sa.Column("odometer", sa.Integer),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("liters", sa.Numeric(12, 3)),
        sa.Column("station", sa.String(120), nullable=False),
        sa.Column("fuel_type", sa.String(50), nullable=False),
        sa.Column("category", sa.String(50), nullable=False),
        sa.Column("note", sa.String(500), nullable=False),
        sa.Column("source_sp_no", sa.String(64), unique=True),
        sa.Column("request_key", sa.String(64), unique=True),
        sa.Column("planned_date", sa.Date), sa.Column("planned_km", sa.Integer),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("sys_user.id"), nullable=False),
        sa.CheckConstraint("amount >= 0 AND (liters IS NULL OR liters > 0)"))
    op.create_index("ix_hr_vehicle_event_vehicle_id", "hr_vehicle_event", ["vehicle_id"])
    op.create_index("ix_hr_vehicle_event_occurred_on", "hr_vehicle_event", ["occurred_on"])
    op.create_table(
        "hr_vehicle_approval_link", *_common(),
        sa.Column("sp_no", sa.String(64), unique=True, nullable=False),
        sa.Column("vehicle_id", sa.BigInteger, sa.ForeignKey("hr_vehicle.id")),
        sa.Column("handled_by", sa.BigInteger, sa.ForeignKey("sys_user.id"), nullable=False))
    op.create_index("ix_hr_vehicle_approval_link_vehicle_id", "hr_vehicle_approval_link", ["vehicle_id"])


def downgrade():
    op.drop_table("hr_vehicle_approval_link")
    op.drop_table("hr_vehicle_event")
    op.drop_table("hr_vehicle")
