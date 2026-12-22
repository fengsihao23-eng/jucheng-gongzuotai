"""Cross-module relations retain opaque pointers only. Source permissions remain authoritative."""
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import mapped_column, Mapped

from app.core.db import Base, TimestampMixin


class OrganizedLink(TimestampMixin, Base):
    __tablename__ = "organized_link"
    module: Mapped[str] = mapped_column(String(48), index=True)
    source_key: Mapped[str] = mapped_column(String(64), unique=True)
    source_version: Mapped[str] = mapped_column(String(64))
    target_key: Mapped[str | None] = mapped_column(String(64), index=True)
    state: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(default=1)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id"))
