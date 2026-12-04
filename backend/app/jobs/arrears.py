"""Periodic WeCom reads for the arrears workspace."""
import logging

from sqlalchemy import select

from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError
from app.jobs.registry import data_sync_job
from app.models import ArrearsTask
from app.services import arrears_ledger_source, arrears_workbook, wecom_authorization

log = logging.getLogger(__name__)


@data_sync_job("arrears_ledger_sync", "欠费概况微盘目录同步", 55)
def sync_ledger(db, params):
    current = arrears_ledger_source.status(db)
    if not current["configured"] or not current["enabled"]:
        return {"rows": 0, "message": "欠费概况目录未配置或已停用"}
    result = arrears_ledger_source.refresh(db)
    return {"rows": result.get("rows", 0), "message": result.get("reason") or "欠费概况已更新"}


@data_sync_job("arrears_workbook_sync", "催收任务共享表同步", 58)
def sync_workbooks(db, params):
    keys = list(db.scalars(select(ArrearsTask.source_key).where(ArrearsTask.is_deleted.is_(False)).distinct()
                           .order_by(ArrearsTask.source_key)))
    if not keys or not wecom_authorization.global_binding(db)["binding_id"]:
        return {"rows": 0, "message": "等待配置催收任务和企业微信读取账号"}
    changed = errors = 0
    for key in keys:
        try:
            result = arrears_workbook.refresh_snapshot(db, key, throttle_seconds=SYNC_MINUTES * 60 - 60)
            changed += result["changed"]
            if result["throttled"]:
                db.rollback()
        except BizError as exc:
            db.rollback()
            errors += exc.code != 40901
        except Exception:
            db.rollback()
            errors += 1
            log.exception("催收共享表读取失败")
    return {"rows": changed, "message": f"已检查 {len(keys)} 项来源，更新 {changed} 项，失败 {errors} 项",
            "status": "failed" if errors else "success"}
