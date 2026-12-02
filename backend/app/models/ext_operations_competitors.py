from datetime import date

from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin


class OpsCompetitor(TimestampMixin, Base):
    __tablename__ = "ops_competitor"
    __table_args__ = (CheckConstraint(
        "signed_on IS NULL OR expires_on IS NULL OR expires_on >= signed_on",
        name="ck_ops_competitor_contract_dates",
    ),)

    project_id: Mapped[int] = mapped_column(ForeignKey("ops_project.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    school_name: Mapped[str] = mapped_column(String(128), server_default="")
    signed_on: Mapped[date | None]
    expires_on: Mapped[date | None]
    latest_update: Mapped[str] = mapped_column(Text, server_default="")
    details: Mapped[str] = mapped_column(Text)
    response: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    revision: Mapped[int] = mapped_column(Integer, server_default="1")
