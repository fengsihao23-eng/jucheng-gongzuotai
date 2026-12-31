"""项目利润表的归档状态和项目经营核对版本。原始项目与凭证独立保存。"""
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON


class FinProfitPosition(Base):
    __tablename__ = "fin_profit_position"
    __table_args__ = (CheckConstraint("state IN ('active','archived','removed')", name="ck_fin_profit_state"),)
    project_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    members: Mapped[list] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(12))
    period: Mapped[str] = mapped_column(String(10))
    snapshot: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int]
    operator_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FinOperatingReview(Base):
    __tablename__ = "fin_operating_review"
    __table_args__ = (UniqueConstraint("project_key", "period", "revision", name="uq_fin_review_version"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    project_key: Mapped[str] = mapped_column(String(80))
    period: Mapped[str] = mapped_column(String(7))
    revision: Mapped[int]
    adjustments: Mapped[dict] = mapped_column(JSON)
    equipment_basis: Mapped[list | None] = mapped_column(JSON)
    source_hash: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(String(300))
    operator_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
