from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSON, TimestampMixin


class HikvisionFeed(Base):
    __tablename__ = "tech_hikvision_feed"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    succeeded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total: Mapped[int | None] = mapped_column(Integer)
    offline: Mapped[int | None] = mapped_column(Integer)
    unknown: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(String(240))
    source: Mapped[str] = mapped_column(String(12))
    records: Mapped[list] = mapped_column(JSON, default=list)


class HikvisionIncident(TimestampMixin, Base):
    __tablename__ = "tech_hikvision_incident"
    __table_args__ = (
        Index("ix_hikvision_open_incident", "kind", "asset_code", unique=True,
              postgresql_where=text("recovered_at IS NULL")),
        Index("ix_hikvision_found_at", "found_at"),
    )

    kind: Mapped[str] = mapped_column(String(16))
    asset_code: Mapped[str] = mapped_column(String(160))
    name: Mapped[str] = mapped_column(String(300))
    region: Mapped[str] = mapped_column(String(400))
    ip: Mapped[str] = mapped_column(String(100))
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    platform_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    platform_duration: Mapped[str | None] = mapped_column(String(64))
    last_offline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    platform_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    initial: Mapped[bool] = mapped_column(Boolean)
    in_scope: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    claimed_by_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id", ondelete="SET NULL"))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claim_withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ordered_by_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id", ondelete="SET NULL"))
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovery_confirmed_by_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id", ondelete="SET NULL"))
    recovery_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class HikvisionSchoolScope(Base):
    __tablename__ = "tech_hikvision_school_scope"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[str] = mapped_column(String(512))
    file_name: Mapped[str] = mapped_column(String(300))
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    installed: Mapped[int] = mapped_column(Integer)
    identities: Mapped[dict] = mapped_column(JSON)


class HikvisionParticipant(Base):
    __tablename__ = "tech_hikvision_participant"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("sys_user.id", ondelete="CASCADE"), primary_key=True)


class HikvisionCollector(Base):
    __tablename__ = "tech_hikvision_collector"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pairing_token_hash: Mapped[str | None] = mapped_column(String(64))
    pairing_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collector_token_hash: Mapped[str | None] = mapped_column(String(64))
    installation_id: Mapped[str | None] = mapped_column(String(64))
    computer: Mapped[str | None] = mapped_column(String(80))
    paired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sequence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
