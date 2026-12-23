"""Department requests and the independently managed import review setting."""
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin


class KbImportPolicy(TimestampMixin, Base):
    __tablename__ = "kb_import_policy"
    __table_args__ = (CheckConstraint("id = 1"),)
    enabled: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=1)
    changed_by: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))


class KbShareRequest(TimestampMixin, Base):
    __tablename__ = "kb_share_request"
    __table_args__ = (
        Index("ix_kb_requester_state", "requester_id", "state"),
        Index("ix_kb_recipient_state", "recipient_id", "state"),
        CheckConstraint("requester_id <> recipient_id AND owner_department <> requester_department"),
    )
    requester_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    recipient_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    requester_department: Mapped[int] = mapped_column(ForeignKey("sys_department.id"))
    owner_department: Mapped[int] = mapped_column(ForeignKey("sys_department.id"))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    version: Mapped[int] = mapped_column(default=1)
    assistant: Mapped[bool]
    kb_share_payload: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
