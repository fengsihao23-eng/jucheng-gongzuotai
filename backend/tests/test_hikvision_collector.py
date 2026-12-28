import secrets
from datetime import timedelta

from sqlalchemy import delete, select

from app.core.timeutil import utcnow
from app.models import HikvisionCollector, HikvisionFeed, HikvisionIncident

BASE = "/api/v1/technical-orders/hikvision"


def test_window_collector_pairing_upload_and_revocation(client, db, login, hikvision_test_scope):
    admin = login("admin")
    token = secrets.token_urlsafe(32)
    installation = secrets.token_urlsafe(32)
    headers = {"X-Hikvision-Collector": token}
    stamp = utcnow()
    resource = {"code": "windows-fixture", "name": "测试点位", "region": "阳江市教育局一键报警平台/测试区域",
                "ip": "192.0.2.30",
                "online": "0", "recording": "", "collectedAt": stamp.isoformat()}
    report = {"sequence": 1, "captured_at": stamp.isoformat(), "camera": {"records": [resource]},
              "encoder": {"records": []}, "unrecorded": {"records": []}}
    try:
        assert client.post(BASE + "/collector/pairing").status_code == 401
        assert client.post(BASE + "/collector/upload", headers=headers, json=report).status_code == 403
        pairing = client.post(BASE + "/collector/pairing", headers=admin).json()["data"]
        claim = {"pairing_code": pairing["code"], "token": token, "installation_id": installation, "computer": "巡检测试电脑"}
        assert client.post(BASE + "/collector/enroll", json=claim).status_code == 200
        assert client.post(BASE + "/collector/enroll", json=claim).status_code == 200
        assert client.post(BASE + "/collector/enroll", json={**claim, "token": secrets.token_urlsafe(32)}).status_code == 403
        db.expire_all()
        stored = db.get(HikvisionCollector, 1)
        assert stored.collector_token_hash != token and stored.pairing_token_hash is None
        assert client.post(BASE + "/collector/upload", headers=headers, json=report).json()["data"]["accepted"]
        assert client.post(BASE + "/collector/upload", headers=headers, json=report).json()["data"]["duplicate"]
        assert client.post(BASE + "/collector/upload", headers=headers, json={**report, "sequence": 2,
                         "captured_at": (stamp + timedelta(seconds=1)).isoformat(),
                         "camera": {"records": [{**resource, "online": "1"}]}}).status_code == 200
        db.expire_all()
        incidents = list(db.scalars(select(HikvisionIncident).where(HikvisionIncident.asset_code == resource["code"])))
        assert len(incidents) == 1 and incidents[0].recovered_at is not None
        dashboard = client.get(BASE, headers=admin).json()["data"]
        assert dashboard["collector"]["connected"] and dashboard["collector"]["computer"] == claim["computer"]
        assert client.post(BASE + "/collector/upload", headers=headers,
                           json={**report, "camera": {"records": [], "error": "矛盾"}}).status_code == 400
        assert client.delete(BASE + "/collector/pairing", headers=admin).status_code == 200
        assert client.post(BASE + "/collector/upload", headers=headers, json=report).status_code == 403
        assert client.post(BASE + "/collector/enroll", json=claim).status_code == 403
    finally:
        db.rollback()
        db.execute(delete(HikvisionCollector))
        db.execute(delete(HikvisionFeed))
        db.execute(delete(HikvisionIncident).where(HikvisionIncident.asset_code == resource["code"]))
        db.commit()
