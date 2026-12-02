"""按学校登记对手合同，动态逐条保留。"""
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin


class MktCompetitorProject(TimestampMixin, Base):
    __tablename__ = "mkt_competitor_project"
    __table_args__ = (CheckConstraint(
        "signed_on IS NULL OR expires_on IS NULL OR expires_on >= signed_on",
        name="ck_competitor_project_contract_dates",
    ),)

    school_name: Mapped[str] = mapped_column(String(128))
    competitor_name: Mapped[str] = mapped_column(String(128))
    signed_on: Mapped[date | None]
    expires_on: Mapped[date | None]
    created_by: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    revision: Mapped[int] = mapped_column(Integer, server_default="1")


class MktCompetitorUpdate(Base):
    __tablename__ = "mkt_competitor_update"
    __table_args__ = (Index("ix_competitor_update_project_order", "project_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("mkt_competitor_project.id"))
    author_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
