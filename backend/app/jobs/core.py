"""平台级定时任务：通讯录同步、审批兜底对账、通知重试。"""
from app.core.config import settings
from app.jobs.registry import data_sync_job, job
from app.services import dispatch_service, notify_service, user_service


@data_sync_job("wecom_addressbook_sync", "企微通讯录同步", 35)
def addressbook_sync(db, params):
    return user_service.sync_addressbook(db)


@data_sync_job("approval_reconcile", "审批兜底拉取对账", 15)
def approval_reconcile(db, params):
    if not settings.approval_reconcile_enabled:
        return {"status": "skipped", "rows": 0, "message": "已停用：企业微信审批接口未授权（301055），开通后把 APPROVAL_RECONCILE_ENABLED 置 true 即恢复"}
    r = dispatch_service.reconcile(db, hours=int(params.get("hours", 24)))
    db.commit()
    return r


@data_sync_job("wecom_personal_sync", "企微个人数据同步", 20)
def personal_sync(db, params):
    from app.services import wecom_sync_service
    return wecom_sync_service.sync_all(db)


@job("notify_retry", "企微消息失败重试", {"minute": "*/5"}, "每 5 分钟")
def notify_retry(db, params):
    n = notify_service.retry_failed(db)
    db.commit()
    return {"rows": n, "message": f"已尝试重新投递 {n} 条，请查看通知记录中的发送结果"}


@job("operation_audit_recover", "操作日志补录", {"minute": "*"}, "每 1 分钟")
def audit_recover(db, params):
    from app.core.operation_audit import recover
    count = recover()
    return {"rows": count, "message": f"恢复 {count} 条操作记录"}


@job("verify_sync_connections", "同步连接复核", {"minute": "3-59/5"}, "每 5 分钟检查暂不可用的同步连接")
def verify_sync_connections(db, params):
    from sqlalchemy import select
    from app.models import ContractWorkbook, FinLedgerOnlineSource, WecomSyncSource
    from app.services import wecom_cli_service as cli

    if settings.source_mode("wecom") != "live" or not cli.directory_ready():
        return {"status": "skipped", "rows": 0, "message": "未开启正式企业通讯录核验"}
    pairs = set()
    for cfg in db.scalars(select(ContractWorkbook.config)):
        if isinstance(cfg, dict) and cfg.get("enabled", True) and type(cfg.get("reader_id")) is int and isinstance(cfg.get("binding_id"),str):
            pairs.add((cfg["reader_id"], cfg["binding_id"]))
    for model, active in ((FinLedgerOnlineSource, FinLedgerOnlineSource.enabled),
                          (WecomSyncSource, WecomSyncSource.automatic)):
        pairs.update(db.execute(select(model.reader_id, model.binding_id).where(active.is_(True))).all())
    recovered = waiting = 0
    for user_id, binding_id in pairs:
        if not user_id or not binding_id:
            continue
        result = cli.recover_sync_reader(user_id, binding_id)
        recovered += int(result == "ready")
        waiting += int(result == "unavailable")
    return {"rows": recovered, "status": "partial" if waiting else "success",
            "message": f"恢复 {recovered} 个同步连接，{waiting} 个稍后再核验"}
