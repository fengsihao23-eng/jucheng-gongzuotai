"""Approved business sources, historical reads, and retained module records."""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin


class WecomSyncSource(TimestampMixin, Base):
    __tablename__ = "wecom_sync_source"
    __table_args__ = (UniqueConstraint("module", "resource_key", "sheet_id"),)

    module: Mapped[str] = mapped_column(String(32), index=True)
    resource_key: Mapped[str] = mapped_column(String(64))
    sheet_id: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))
    location: Mapped[dict] = mapped_column(JSON)
    reader_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"))
    binding_id: Mapped[str] = mapped_column(String(32))
    scope: Mapped[str] = mapped_column(String(64))
    mapping: Mapped[dict] = mapped_column(JSON)
    audience: Mapped[list[int]] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer)
    interval_minutes: Mapped[int] = mapped_column(Integer)
    automatic: Mapped[bool] = mapped_column(Boolean)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WecomSyncRun(TimestampMixin, Base):
    __tablename__ = "wecom_sync_run"

    source_id: Mapped[int] = mapped_column(ForeignKey("wecom_sync_source.id"), index=True)
    config_revision: Mapped[int] = mapped_column(Integer)
    intent: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    expected_revision: Mapped[str | None] = mapped_column(String(64))
    content_revision: Mapped[str | None] = mapped_column(String(64))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report: Mapped[dict] = mapped_column(JSON)
    rows: Mapped[list] = mapped_column(JSON, deferred=True)


class WecomSyncRecord(TimestampMixin, Base):
    __tablename__ = "wecom_sync_record"
    __table_args__ = (UniqueConstraint("source_id", "identity"),)

    source_id: Mapped[int] = mapped_column(ForeignKey("wecom_sync_source.id"), index=True)
    last_run_id: Mapped[int] = mapped_column(ForeignKey("wecom_sync_run.id"))
    mapping_revision: Mapped[int] = mapped_column(Integer)
    identity: Mapped[str] = mapped_column(String(64))
    position: Mapped[str] = mapped_column(String(200))
    values: Mapped[dict] = mapped_column(JSON)
    links: Mapped[dict] = mapped_column(JSON)
    present: Mapped[bool] = mapped_column(Boolean)
