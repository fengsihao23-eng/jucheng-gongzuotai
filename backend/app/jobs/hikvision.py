"""Scheduled refresh of the school installation decisions from the company drive."""
from app.jobs.registry import data_sync_job
from app.services import hikvision_school_scope


@data_sync_job("hikvision_school_scope_sync", "海康巡检学校台账同步", 53)
def sync_school_scope(db, params):
    return hikvision_school_scope.refresh(db)
