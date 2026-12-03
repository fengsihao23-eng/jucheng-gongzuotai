"""Poll approved module sources and recover queued reads after an API restart."""
from app.core.data_sync import MODULE_SYNC_MINUTE
from app.jobs.registry import data_sync_job
from app.services import wecom_sync


@data_sync_job("wecom_module_sync", "工作台模块企微资料同步", MODULE_SYNC_MINUTE)
def sync_modules(db, params):
    return wecom_sync.scheduled(db)
