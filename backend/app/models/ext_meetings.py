"""工作台共享会议库。覆盖录音、转写、AI 整理、可交互方案白板、人工审核、一键归档与 Anarlog 同步。"""
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSON, TimestampMixin


class MeetingRecord(TimestampMixin, Base):
    __tablename__ = "meeting_record"
    __table_args__ = (
        Index("ix_meeting_record_owner", "owner_id"),
        Index("ix_meeting_record_started_at", "started_at"),
        Index("ix_meeting_record_review_status", "review_status"),
        Index("ix_meeting_record_external_key", "external_key"),
    )

    title: Mapped[str] = mapped_column(String(200))
    owner_id: Mapped[int] = mapped_column(ForeignKey("sys_user.id"), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(24), default="workbench")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    visibility: Mapped[str] = mapped_column(String(16), default="company")
    department_ids: Mapped[list] = mapped_column(JSON, default=list)
    member_ids: Mapped[list] = mapped_column(JSON, default=list)
    audio_file_id: Mapped[int | None] = mapped_column(ForeignKey("sys_file.id"))
    transcript: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    action_items: Mapped[list] = mapped_column(JSON, default=list)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(Integer, default=1)

    # 完整工作流字段：审核闭环、结构化决策/风险、时间轴转写、方案白板、四模块归档留痕、外部同步键
    review_status: Mapped[str] = mapped_column(String(24), default="draft", server_default="draft")
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("sys_user.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str] = mapped_column(Text, default="", server_default="")
    review_logs: Mapped[list] = mapped_column(JSON, default=list)
    decisions: Mapped[list] = mapped_column(JSON, default=list)
    risks: Mapped[list] = mapped_column(JSON, default=list)
    keywords: Mapped[list] = mapped_column(JSON, default=list)
    transcript_segments: Mapped[list] = mapped_column(JSON, default=list)
    whiteboard: Mapped[dict] = mapped_column(JSON, default=dict)
    archive_records: Mapped[list] = mapped_column(JSON, default=list)
    external_key: Mapped[str | None] = mapped_column(String(128))

    owner = relationship("SysUser", foreign_keys=[owner_id], lazy="select")
    reviewer = relationship("SysUser", foreign_keys=[reviewer_id], lazy="select")
