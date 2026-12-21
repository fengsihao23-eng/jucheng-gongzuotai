"""Decisions about source-backed monthly collections, with their original evidence."""
from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin


class WorkbookCollectionReceiptReview(TimestampMixin, Base):
    __tablename__ = "workbook_collection_receipt_review"
    __table_args__ = (Index("ix_collection_receipt_review_period", "workbook_id", "period", "id"),)

    workbook_id: Mapped[int] = mapped_column(ForeignKey("contract_workbook.id", ondelete="CASCADE"))
    period: Mapped[str] = mapped_column(String(7))
    issue_key: Mapped[str] = mapped_column(String(64))
    source_revision: Mapped[str] = mapped_column(String(64))
    author_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict] = mapped_column(JSON)
    payments: Mapped[list] = mapped_column(JSON)
