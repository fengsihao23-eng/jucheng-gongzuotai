"""小聚 U13 知识图谱 Wiki 与 U14 个人长期工作记忆数据模型。

- XiaoJuUserMemory (xiaoju_user_memories)：严格绑定 user_id 的可控个人/岗位长期工作记忆。
- KbWikiLinkCache (kb_wiki_link_cache)：可选轻量单文档出链缓存表（仅存原始出链词条，
  不存跨文档解析结果，避免跨用户权限缓存污染；运行时默认纯计算保证零迁移脆弱性）。
"""
from sqlalchemy import Boolean, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TimestampMixin


class XiaoJuUserMemory(TimestampMixin, Base):
    """用户可控的个人/岗位长期工作记忆。"""

    __tablename__ = "xiaoju_user_memories"
    __table_args__ = (
        UniqueConstraint("user_id", "mem_key", name="uq_xiaoju_user_memories_user_key"),
        Index("ix_xiaoju_user_memories_user_pinned_updated", "user_id", "pinned", "updated_at"),
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("sys_user.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    mem_key: Mapped[str] = mapped_column(String(80), nullable=False)
    # 支持 preference / focus_project / report_style / terminology / workflow
    category: Mapped[str] = mapped_column(
        String(32),
        default="preference",
        server_default="preference",
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    pinned: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )
    source: Mapped[str] = mapped_column(
        String(32),
        default="manual",
        server_default="manual",
        nullable=False,
    )


class KbWikiLinkCache(TimestampMixin, Base):
    """可选单文档 [[双向链接]] 轻量提取缓存。

    仅记录单篇源文档解析出的原始目标标题，绝不记录跨文档解析状态或目标 doc_id，
    以保证每次图谱构建均按当前用户实时权限解析，零跨权限泄露风险。
    """

    __tablename__ = "kb_wiki_link_cache"
    __table_args__ = (
        UniqueConstraint("doc_id", "target_title", name="uq_kb_wiki_link_cache_doc_target"),
        Index("ix_kb_wiki_link_cache_target", "target_title"),
    )

    doc_id: Mapped[int] = mapped_column(
        ForeignKey("kb_document.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    target_title: Mapped[str] = mapped_column(String(200), nullable=False)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)


__all__ = ["XiaoJuUserMemory", "KbWikiLinkCache"]
