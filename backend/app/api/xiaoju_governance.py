"""小聚 AI 治理观测看板与防篡改审计链验真 API（U21 / U22）。

所有接口仅限平台管理员（p.is_admin）访问，严格遵守最小权限与审计留痕规范。
"""
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.db import get_db
from app.core.deps import Principal, client_ip, get_principal, require_section
from app.core.response import forbidden, ok
from app.services import audit_chain, xiaoju_telemetry

governance_router = APIRouter(prefix="/assistant/governance", tags=["小聚AI治理"],
                              dependencies=[Depends(require_section("workspace", "xiaoju_governance"))])
router = governance_router


def _require_admin(p: Principal) -> Principal:
    if not p.is_admin:
        raise forbidden("仅平台管理员可访问小聚 AI 治理看板")
    return p


@governance_router.get("/overview")
def governance_overview(
    days: int = Query(30, ge=1, le=365),
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """获取小聚 AI 治理观测看板全维统计（任务成功率、耗时、快路径/降级率、确认采纳、成本、模型、部门、MCP 与哈希链摘要）。"""
    _require_admin(p)
    return ok(xiaoju_telemetry.build_governance_overview(db, days=days))


@governance_router.post("/audit-verify")
def governance_audit_verify(
    request: Request,
    limit: int = Query(5000, ge=1, le=50000),
    p: Principal = Depends(get_principal),
    db: Session = Depends(get_db),
):
    """执行 SHA-256 防篡改审计哈希链逐条验真，并返回完整性状态与异常记录列表。"""
    _require_admin(p)
    result = audit_chain.verify_audit_chain(db, limit=limit)
    log_op(
        db,
        p.id,
        "governance.audit_verify",
        "audit_hash_chain",
        str(result.get("last_seq", 0)),
        after={
            "intact": result["intact"],
            "verified": result["verified"],
            "total_chained": result["total_chained"],
            "broken_count": len(result["broken_ids"]),
        },
        ip=client_ip(request),
    )
    db.commit()
    return ok(result)
