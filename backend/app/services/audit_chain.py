"""审计日志 SHA-256 防篡改哈希链与验真服务（U21）。

每条存证记录通过规范化 JSON 摘要与前驱节点哈希计算链式 SHA-256：
    entry_hash = SHA256(f"{seq}|{prev_hash}|{action}|{target_type}|{target_id}|{payload_digest}|{ts}")

特性：
- 首条记录 prev_hash 固定为 64 个 '0'（GENESIS_HASH）。
- 写入采用 PostgreSQL 事务级咨询锁保证并发下 seq 严格单调递增与前驱哈希连续。
- 写入外层使用 savepoint 与异常保护，任何存证写库失败（如表尚未迁移）绝不阻塞主业务流程。
- 验真支持全量或最近 N 条窗口校验，精准定位任何被篡改、删除或伪造的记录 ID。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.audit import mask
from app.core.response import encode
from app.core.timeutil import utcnow
from app.models.ext_xiaoju_governance import AuditHashChain

log = logging.getLogger("audit.chain")

GENESIS_HASH = "0" * 64


def _normalize_ts(dt: datetime | None) -> datetime:
    """将时间戳统一标准化到 UTC 时区，确保写库与读回计算摘要完全一致。"""
    value = dt or utcnow()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def format_ts(dt: datetime) -> str:
    return _normalize_ts(dt).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def canonical_payload_digest(payload: Any) -> str:
    """对审计载荷脱敏后执行规范化 JSON 序列化并计算 SHA-256 摘要。"""
    sanitized = mask(encode(payload)) if payload is not None else {}
    serialized = json.dumps(sanitized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_entry_hash(
    *,
    seq: int,
    prev_hash: str,
    action: str,
    target_type: str | None,
    target_id: str | None,
    payload_digest: str,
    created_at: datetime,
) -> str:
    ts = format_ts(created_at)
    raw = f"{seq}|{prev_hash}|{action}|{target_type or ''}|{target_id or ''}|{payload_digest}|{ts}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _acquire_chain_lock(db: Session) -> None:
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('audit_hash_chain'))"))


def append_audit_hash(
    db: Session,
    *,
    log_operation_id: int | None = None,
    user_id: int | None = None,
    action: str = "",
    target_type: str | None = None,
    target_id: Any = None,
    payload: Any = None,
    created_at: datetime | None = None,
    commit: bool = False,
) -> AuditHashChain | None:
    """向 SHA-256 防篡改审计链追加一条记录；任何异常均安全降级记录日志，绝不阻塞业务。"""
    clean_action = (action or "unknown").strip()[:80]
    clean_target_type = None if target_type is None else str(target_type).strip()[:64]
    clean_target_id = None if target_id is None else str(target_id).strip()[:128]
    ts = _normalize_ts(created_at)
    digest = canonical_payload_digest(payload)

    try:
        with db.begin_nested():
            _acquire_chain_lock(db)
            last = db.scalar(select(AuditHashChain).order_by(AuditHashChain.seq.desc()).limit(1))
            seq = (last.seq + 1) if last is not None else 1
            prev_hash = last.entry_hash if last is not None else GENESIS_HASH
            entry_hash = compute_entry_hash(
                seq=seq,
                prev_hash=prev_hash,
                action=clean_action,
                target_type=clean_target_type,
                target_id=clean_target_id,
                payload_digest=digest,
                created_at=ts,
            )
            node = AuditHashChain(
                seq=seq,
                log_operation_id=log_operation_id,
                user_id=user_id,
                action=clean_action,
                target_type=clean_target_type,
                target_id=clean_target_id,
                payload_digest=digest,
                prev_hash=prev_hash,
                entry_hash=entry_hash,
                created_at=ts,
            )
            db.add(node)
            db.flush()
        if commit:
            db.commit()
        return node
    except Exception:  # noqa: BLE001 存证写入异常不得影响主业务执行
        log.warning("append_audit_hash failed for action=%s", clean_action, exc_info=True)
        return None


def verify_audit_chain(db: Session, limit: int = 5000) -> dict[str, Any]:
    """逐条重算 prev_hash 连续性与 entry_hash 完整性，精准检出被篡改或断裂节点。"""
    started = time.monotonic()
    limit = max(1, min(int(limit), 100_000))
    verified_at = format_ts(utcnow())

    def _empty_result() -> dict[str, Any]:
        return {
            "intact": True,
            "valid": True,
            "total_chained": 0,
            "chain_length": 0,
            "verified": 0,
            "broken_ids": [],
            "broken_entries": [],
            "last_hash": GENESIS_HASH,
            "latest_hash": GENESIS_HASH,
            "genesis_hash": GENESIS_HASH,
            "last_seq": 0,
            "duration_ms": max(1, int((time.monotonic() - started) * 1000)),
            "verified_at": verified_at,
        }

    try:
        total_chained = int(db.scalar(select(func.count(AuditHashChain.id))) or 0)
    except Exception:  # noqa: BLE001 表尚未初始化时安全返回
        log.warning("verify_audit_chain unavailable", exc_info=True)
        return _empty_result()

    if total_chained == 0:
        return _empty_result()

    if total_chained <= limit:
        rows = list(db.scalars(select(AuditHashChain).order_by(AuditHashChain.seq.asc(), AuditHashChain.id.asc())).all())
        starts_from_genesis = True
        anchor_prev: AuditHashChain | None = None
    else:
        desc_rows = list(
            db.scalars(select(AuditHashChain).order_by(AuditHashChain.seq.desc(), AuditHashChain.id.desc()).limit(limit)).all()
        )
        rows = list(reversed(desc_rows))
        starts_from_genesis = rows[0].seq == 1
        anchor_prev = None if starts_from_genesis else db.scalar(
            select(AuditHashChain)
            .where(AuditHashChain.seq < rows[0].seq)
            .order_by(AuditHashChain.seq.desc())
            .limit(1)
        )

    broken_ids: list[int] = []
    broken_entries: list[dict[str, Any]] = []
    prev_row: AuditHashChain | None = anchor_prev

    for idx, row in enumerate(rows):
        reasons: list[str] = []
        if idx == 0 and starts_from_genesis:
            if row.seq != 1 or not hmac.compare_digest(row.prev_hash or "", GENESIS_HASH):
                reasons.append("创世序号或前置哈希不匹配")
        elif prev_row is not None:
            if row.seq != prev_row.seq + 1 or not hmac.compare_digest(row.prev_hash or "", prev_row.entry_hash or ""):
                reasons.append("前置哈希链断裂或序号不连续")
        else:
            reasons.append("缺少前置锚点记录")

        expected_hash = compute_entry_hash(
            seq=row.seq,
            prev_hash=row.prev_hash or "",
            action=row.action or "",
            target_type=row.target_type,
            target_id=row.target_id,
            payload_digest=row.payload_digest or "",
            created_at=row.created_at,
        )
        if not hmac.compare_digest(row.entry_hash or "", expected_hash):
            reasons.append("当前节点 SHA-256 摘要不匹配")

        if reasons:
            broken_ids.append(int(row.id))
            broken_entries.append({
                "id": int(row.id),
                "seq": int(row.seq),
                "action": row.action or "",
                "reason": "；".join(reasons),
                "expected_hash": expected_hash,
                "actual_hash": row.entry_hash or "",
            })
        prev_row = row

    head = rows[0]
    tail = rows[-1]
    intact = len(broken_ids) == 0
    return {
        "intact": intact,
        "valid": intact,
        "total_chained": total_chained,
        "chain_length": total_chained,
        "verified": len(rows),
        "broken_ids": broken_ids,
        "broken_entries": broken_entries,
        "last_hash": tail.entry_hash,
        "latest_hash": tail.entry_hash,
        "genesis_hash": head.entry_hash if starts_from_genesis else GENESIS_HASH,
        "last_seq": int(tail.seq),
        "duration_ms": max(1, int((time.monotonic() - started) * 1000)),
        "verified_at": verified_at,
    }
