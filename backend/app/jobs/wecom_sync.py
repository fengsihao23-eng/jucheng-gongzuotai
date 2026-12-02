"""Poll approved module sources and recover queued reads after an API restart."""
from app.jobs.registry import job
from app.services import wecom_sync


@job("wecom_module_sync", "工作台模块企微资料同步", {"minute": "*/5"}, "每 5 分钟检查待执行来源")
def sync_modules(db, params):
    return wecom_sync.scheduled(db)
