"""公司车辆。审批继续使用企微审批原表，关联记录不复制审批内容。"""
from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, Money, TimestampMixin


class HrVehicle(TimestampMixin, Base):
    __tablename__ = "hr_vehicle"
    __table_args__ = (CheckConstraint("odometer >= 0 AND remind_km >= 0 AND remind_days >= 0"),)
    plate: Mapped[str] = mapped_column(String(16), unique=True)
    model: Mapped[str] = mapped_column(String(100), default="")
    keeper_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id"), index=True)
    intake_data: Mapped[dict | None] = mapped_column(JSON)
    active: Mapped[bool] = mapped_column(default=True)
    insurance_due: Mapped[date | None]
    inspection_due: Mapped[date | None]
    service_due: Mapped[date | None]
    next_service_km: Mapped[int | None]
    odometer: Mapped[int | None] = mapped_column(Integer().evaluates_none(), default=0)
    remind_days: Mapped[int] = mapped_column(Integer, default=30)
    remind_km: Mapped[int] = mapped_column(Integer, default=500)
    note: Mapped[str] = mapped_column(String(500), default="")
    revision: Mapped[int] = mapped_column(Integer, default=1)


class HrVehicleEvent(TimestampMixin, Base):
    __tablename__ = "hr_vehicle_event"
    __table_args__ = (CheckConstraint("amount >= 0 AND (liters IS NULL OR liters > 0)"),)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("hr_vehicle.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    occurred_on: Mapped[date] = mapped_column(index=True)
    odometer: Mapped[int | None]
    amount: Mapped[Decimal] = mapped_column(Money, default=Decimal("0"))
    liters: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    station: Mapped[str] = mapped_column(String(120), default="")
    fuel_type: Mapped[str] = mapped_column(String(50), default="")
    category: Mapped[str] = mapped_column(String(50), default="")
    note: Mapped[str] = mapped_column(String(500), default="")
    source_sp_no: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    request_key: Mapped[str | None] = mapped_column(String(64), unique=True)
    planned_date: Mapped[date | None]
    planned_km: Mapped[int | None]
    revision: Mapped[int] = mapped_column(Integer, default=1)


class HrVehicleApprovalLink(TimestampMixin, Base):
    __tablename__ = "hr_vehicle_approval_link"
    sp_no: Mapped[str] = mapped_column(String(64), unique=True)
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("hr_vehicle.id"), index=True)
    keep_unassigned: Mapped[bool] = mapped_column(default=False, server_default="false")
    handled_by: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    revision: Mapped[int] = mapped_column(Integer, default=1)
