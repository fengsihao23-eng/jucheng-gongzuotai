from datetime import timedelta

from app.core.timeutil import TZ

SYNC_HOURS = 2
SYNC_MINUTES = SYNC_HOURS * 60
SYNC_LABEL = "每 2 小时"
MODULE_SYNC_MINUTE = 45


def sync_window(at):
    local = at.astimezone(TZ)
    return local.replace(hour=local.hour - local.hour % SYNC_HOURS, minute=0, second=0, microsecond=0)


def next_sync_at(at, minute):
    slot = sync_window(at) + timedelta(minutes=minute)
    return slot if slot > at else slot + timedelta(hours=SYNC_HOURS)
