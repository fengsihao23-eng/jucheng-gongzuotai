"""小聚 AI 治理与审计哈希链数据模型（U21 / U22）。

- audit_hash_chain：防篡改 SHA-256 链式存证表，按递增 seq 与前驱哈希链式锁定审计记录。
- xiaoju_telemetry_events：小聚任务执行遥测表，记录模型、耗时、Token、估算成本、确认采纳与脱敏错误归因。
"""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class AuditHashChain(Base):
    """SHA-256 防篡改审计哈希链节点。"""

    __tablename__ = "audit_hash_chain"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    seq: Mapped[int] = mapped_column(BigInteger, unique=True, index=True, nullable=False)
    log_operation_id: Mapped[int | None] = mapped_column(BigInteger, index=True, nullable=True)
    user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)


class XiaojuTelemetryEvent(Base):
    """小聚任务执行遥测与治理观测事件。"""

    __tablename__ = "xiaoju_telemetry_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    dept_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(80), nullable=True)
    mode: Mapped[str] = mapped_column(String(24), default="business", nullable=False)
    persona_id: Mapped[str | None] = mapped_column(String(48), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    fastpath: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    turns: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tool_calls_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    operations_json: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    est_cost_cny: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    # accepted | edited | rejected | expired
    confirm_outcome: Mapped[str | None] = mapped_column(String(24), nullable=True)
    # timeout | rate_limit | permission | validation | model_error | cancelled
    error_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, nullable=False)
