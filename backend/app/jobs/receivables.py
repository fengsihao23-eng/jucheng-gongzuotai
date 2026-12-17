import logging

from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.core.timeutil import today
from app.jobs.registry import data_sync_job, job
from app.models import FinReceivablesSourceRow
from app.services import dict_service, receivables_service as ledger, receivables_sync as sync

log = logging.getLogger(__name__)


@job("collection_feedback_reminders", "回款到期与反馈提醒", {"hour": 9, "minute": 0}, "每天 09:00（北京时间）检查回款到期和日/周反馈节点")
def collection_feedback_reminders(db, params):
    from app.services.collection_reminders import scan
    result = scan(db)
    db.commit()
    return result


@job("collection_owner_followup_reminders", "预估回款负责人跟进提醒",
     {"day_of_week": "tue,fri", "hour": 10, "minute": 0}, "每周二、周五 10:00（北京时间）提醒未收项目负责人",
     idempotency=lambda _: f"collection_owner_followup:{today().isoformat()}")
def collection_owner_followup_reminders(db, params):
    from app.services import collection_reminders, notify_service

    if settings.source_mode("wecom") != "live" or today().weekday() not in (1, 4):
        return {"rows": 0, "message": "当前未到正式端负责人提醒日"}
    count, notices = collection_reminders.scan_owner_followups(db)
    db.commit()
    notify_service.deliver_committed(notices)
    return {"rows": count, "message": f"已生成 {count} 位负责人回款跟进提醒"}


@data_sync_job("receivables_source_sync", "开票与收款固定来源同步", 30)
def sync_sources(db, params):
    configs = dict_service.items(db, "receivables_source")
    changed = posted = 0
    failures = []
    for key, config in configs.items():
        if not isinstance(config, dict) or config.get("enabled") is not True:
            continue
        source = f"wecom:{key}"
        try:
            kind = config.get("kind")
            if kind not in sync.MODELS or len(source) > 80:
                raise ValueError("invalid source definition")
            records = sync.fetch_source(db, config)
            changed += sync.stage(db, source, kind, records, snapshot=True)
            if config.get("auto_apply") is True:
                pending = db.scalars(select(FinReceivablesSourceRow).where(
                    FinReceivablesSourceRow.source_key == source, FinReceivablesSourceRow.state == "pending")
                    .order_by(FinReceivablesSourceRow.id)).all()
                for row in pending:
                    result = sync.apply_row(db, row, row.version, config["reader_id"])
                    posted += result.state == "applied"
            db.commit()
        except Exception as exc:
            db.rollback()
            if not isinstance(exc, BizError):
                log.warning("固定财务来源同步异常：%s (%s)", key, type(exc).__name__)
            failures.append(f"{key}：{exc.message if isinstance(exc, BizError) else '配置或源表格式无效'}")
    if posted:
        ledger.invalidate()
    if failures:
        raise RuntimeError(f"已更新 {changed} 行、入账 {posted} 行；失败：" + "；".join(failures)[:1200])
    return {"rows": changed, "message": f"更新待核对记录 {changed} 行，自动入账 {posted} 行"}
