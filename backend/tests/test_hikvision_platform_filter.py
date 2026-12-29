from app.core.timeutil import utcnow
from sqlalchemy import delete

from app.models import HikvisionFeed, HikvisionIncident
from app.services import hikvision_monitor as monitor
from tests.test_hikvision_monitor import item


def test_only_target_platform_records_with_ip_enter_scope(db, hikvision_test_scope):
    db.execute(delete(HikvisionFeed))
    db.execute(delete(HikvisionIncident))
    db.commit()
    now = utcnow()
    valid = item("target-valid", "0")
    other_platform = {**item("other-platform", "0"),
                      "region": "阳江市校园安全管理平台/测试区域"}
    missing_ip = {**item("missing-ip", "0"), "ip": "--"}
    monitor.apply_poll(db, {
        "camera": {"records": [valid, other_platform, missing_ip]},
        "encoder": {"records": [item("encoder-valid", "0")]},
        "unrecorded": {"records": [item("unrecorded-valid", "1", "0")]},
    }, seen_at=now, send_notifications=False)
    db.commit()
    feeds = monitor.feed_map(db)
    assert (feeds["camera"].total, feeds["camera"].offline) == (1, 1)
    assert monitor.feed_subtypes(feeds["camera"], "camera")["camera"]["offline"] == 1
    assert monitor.encoder_subtypes(feeds["encoder"])["recorder"]["offline"] == 1
    assert {row.asset_code for row in db.scalars(monitor.visible_incidents())} == {"target-valid", "encoder-valid"}
