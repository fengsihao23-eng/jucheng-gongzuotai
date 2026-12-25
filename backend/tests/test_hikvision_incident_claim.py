from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from sqlalchemy import delete, select

from app.core.timeutil import utcnow
from app.models import HikvisionIncident, HikvisionParticipant, LogOperation, SysUserPermission
from app.services import hikvision_monitor as monitor
from tests.test_hikvision_monitor import BASE, auth, item, user


def test_manual_claim_withdrawal_and_concurrent_updates(client, db, login, hikvision_test_scope):
    admin = login("admin")
    people = [user(db, f"hk-claim-{n}", f"接单测试{n}") for n in (1, 2)]
    observer = user(db, "hk-claim-observer", "只读测试")
    db.get(SysUserPermission, observer.id).buttons = ["technical_orders:team"]
    code = "manual-claim-camera"
    stamp = utcnow()
    db.add(HikvisionIncident(kind="camera", asset_code=code, name="接单测试设备", region="测试区域", ip="192.0.2.20",
                             found_at=stamp, last_offline_at=stamp, initial=False, in_scope=True))
    db.commit()
    incident_id = db.scalar(select(HikvisionIncident.id).where(HikvisionIncident.asset_code == code))
    url = f"{BASE}/records/{incident_id}/claim"

    def claim_view(headers):
        response = client.get(BASE + "/records", headers=headers, params={"keyword": code})
        assert response.status_code == 200
        return response.json()["data"]["items"][0]["claim"]

    def update(headers, claimed, expected=None):
        return client.patch(url, headers=headers, json={"claimed": claimed, "expected_claimed_at": expected})

    try:
        for person in people:
            assert client.post(BASE + "/participants", headers=admin, json={"user_id": person.id}).status_code == 200
        headers = [auth(person) for person in people]
        readonly = auth(observer)
        assert claim_view(headers[0]) == {"claimed": False, "claimed_at": None, "claimed_by": None,
                                          "can_claim": True, "can_withdraw": False}
        assert not claim_view(readonly)["can_claim"]
        assert update(readonly, True).status_code == 403
        assert client.patch(url, json={"claimed": True}).status_code == 401

        barrier = Barrier(2, timeout=5)

        def concurrent_claim(actor):
            barrier.wait()
            return update(actor, True)

        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(concurrent_claim, headers))
        assert sorted(r.status_code for r in responses) == [200, 409]
        winner = next(i for i, response in enumerate(responses) if response.status_code == 200)
        other = 1 - winner
        claimed = responses[winner].json()["data"]
        assert claimed["claimed_by"] == people[winner].name and claimed["can_withdraw"]
        assert update(headers[winner], True).json()["data"]["claimed_at"] == claimed["claimed_at"]
        assert not claim_view(headers[other])["can_withdraw"]
        assert update(headers[other], False, claimed["claimed_at"]).status_code == 403

        monitor._record_offline(db, "camera", monitor._query_records([item(code, "0")]), stamp + timedelta(seconds=2), False)
        db.commit()
        assert claim_view(headers[winner]) == claimed
        assert not update(headers[winner], False, claimed["claimed_at"]).json()["data"]["claimed"]
        reassigned = update(headers[other], True).json()["data"]
        assert reassigned["claimed_by"] == people[other].name
        assert update(admin, False, claimed["claimed_at"]).status_code == 409
        assert update(admin, False, reassigned["claimed_at"]).status_code == 200
        assert update(admin, True).status_code == 200

        monitor._record_offline(db, "camera", monitor._query_records([item(code, "1")]), stamp + timedelta(seconds=4), False)
        db.commit()
        assert update(admin, True).status_code == 404
        monitor._record_offline(db, "camera", monitor._query_records([item(code, "0")]), stamp + timedelta(seconds=6), False)
        db.commit()
        assert not claim_view(admin)["claimed"]
        changes = list(db.scalars(select(LogOperation.action).where(
            LogOperation.target_type == "hikvision_incident", LogOperation.target_id == str(incident_id)
        ).order_by(LogOperation.id)))
        assert changes == ["hikvision_incident_claim", "hikvision_incident_withdraw", "hikvision_incident_claim",
                           "hikvision_incident_withdraw", "hikvision_incident_claim"]
    finally:
        db.rollback()
        db.execute(delete(HikvisionIncident).where(HikvisionIncident.asset_code == code))
        db.execute(delete(HikvisionParticipant).where(HikvisionParticipant.user_id.in_([person.id for person in people])))
        db.commit()
