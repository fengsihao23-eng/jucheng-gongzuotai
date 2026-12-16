"""项目经营表的财务月度上传、手工补录与原记录排除标记。"""
from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, Date, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin


class FinOperatingAmount(TimestampMixin, Base):
    __tablename__ = "fin_operating_amount"
    __table_args__ = (
        UniqueConstraint("project_key", "entry_key", name="uq_fin_operating_amount"),
        CheckConstraint("kind IN ('manual', 'upload', 'exclude', 'assignment')", name="ck_fin_operating_kind"),
        Index("uq_fin_operating_assignment", "entry_key", unique=True, postgresql_where=text("kind = 'assignment'")),
    )

    project_key: Mapped[str] = mapped_column(String(80))
    entry_key: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(12))
    entry_date: Mapped[date] = mapped_column(Date)
    metric: Mapped[str] = mapped_column(String(24))
    amount: Mapped[Decimal]
    note: Mapped[str] = mapped_column(String(200))
    file_sha256: Mapped[str | None] = mapped_column(String(64))
    operator_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
