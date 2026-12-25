"""小聚主动型定时数字员工调度任务（U17）。

严格只读聚合，每个订阅账号独立按其本人权限生成并推送，绝不发起任何业务写入。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.timeutil import TZ, now, today
from app.jobs.registry import job
from app.services import xiaoju_proactive


def _parse_now(params: dict | None) -> datetime | None:
    if not params or not params.get("now"):
        return None
    raw = params["now"]
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=TZ)
    parsed = datetime.fromisoformat(str(raw))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=TZ)


@job(
    "xiaoju_daily_brief",
    "小聚主动每日早报推送",
    {"minute": 5},
    "每小时 05 分按订阅时段派发",
    idempotency=lambda p: f"xiaoju_daily_brief:{p.get('hour_key') or now().strftime('%Y-%m-%d-%H')}",
)
def job_xiaoju_daily_brief(db: Session | None = None, params: dict | None = None) -> dict:
    """按用户订阅小时派发每日只读早报。支持调度引擎注入 Session 或无参独立调用。"""
    ref_dt = _parse_now(params)
    if db is not None:
        return xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="daily", now=ref_dt)
    with SessionLocal() as session:
        return xiaoju_proactive.run_scheduled_proactive_dispatch(session, mode="daily", now=ref_dt)


@job(
    "xiaoju_weekly_risk",
    "小聚主动周度风险巡检推送",
    {"hour": 8, "minute": 30},
    "每日 08:30 按订阅周几派发周度风险红黄榜",
    idempotency=lambda p: f"xiaoju_weekly_risk:{p.get('date') or today().isoformat()}",
)
def job_xiaoju_weekly_risk(db: Session | None = None, params: dict | None = None) -> dict:
    """按用户订阅周几派发周度只读风险红黄榜。支持调度引擎注入 Session 或无参独立调用。"""
    ref_dt = _parse_now(params)
    if db is not None:
        return xiaoju_proactive.run_scheduled_proactive_dispatch(db, mode="weekly", now=ref_dt)
    with SessionLocal() as session:
        return xiaoju_proactive.run_scheduled_proactive_dispatch(session, mode="weekly", now=ref_dt)
