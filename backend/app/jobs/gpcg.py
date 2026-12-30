"""阳江政府采购日报每日定时任务（每日 14:30 自动采集 + DeepSeek V4 Flash 推理 + 双渠道推送）。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.jobs.registry import job
from app.services.gpcg.pipeline import resolve_target_date, run_daily_pipeline


def _idempotency_key(params: dict | None) -> str | None:
    p = params or {}
    if p.get("dry_run"):
        return None
    return f"yangjiang_gpcg_daily:{resolve_target_date(p)}"


@job(
    "yangjiang_gpcg_daily",
    "阳江政府采购日报（抓取+AI推理+推送）",
    {"hour": 14, "minute": 30},
    "每日 14:30",
    idempotency=_idempotency_key,
)
def yangjiang_gpcg_daily(db: Session, params: dict) -> dict:
    p = params or {}
    return run_daily_pipeline(
        db,
        date_str=p.get("date"),
        dry_run=bool(p.get("dry_run", False)),
        skip_group=bool(p.get("skip_group", False)),
        skip_workbench=bool(p.get("skip_workbench", False)),
        force_reason=bool(p.get("force_reason", False)),
    )
