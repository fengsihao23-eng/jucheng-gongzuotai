"""车辆通知闭环。只投递给当前测试桩，审批、里程和车辆档案均不由扫描任务写入。"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.api import notify, portal
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.integration.wecom.base import SendResult
from app.jobs.hr import hr_vehicle_alert
from app.jobs.registry import JOBS
from app.models import HrVehicle, SysDepartment, SysNotify, SysUser, SysUserPermission
from app.services import notify_service, vehicle_notices as rules
from tests.test_admin_department_roles import isolated_db  # noqa: F401

DAY = date(2026, 12, 22)


@pytest.fixture
def delivery(monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", DAY.isoformat())
    result = SimpleNamespace(success=True, attempts=[])

    def deliver(users, message):
        if any(u.startswith("fleet-test-") for u in users):
            result.attempts.append((users, message))
        return SendResult(ok=result.success, error=None if result.success else "模拟重试")

    monkeypatch.setattr(notify_service, "get_wecom", lambda: SimpleNamespace(send_app_message=deliver))
    return result


def _user(db, department="RS", *, allowed=True, scope="self"):
    user = SysUser(name="车辆测试", wecom_userid="fleet-test-" + uuid4().hex, workbench_enabled=True,
                   department_id=db.scalar(select(SysDepartment.id).where(SysDepartment.dept_code == department)))
    db.add(user)
    db.flush()
    db.add(SysUserPermission(user_id=user.id, menus=["hr", "portal"], buttons=[],
                             sections={"hr": ["vehicles"] if allowed else ["employees"]}, data_scope=scope))
    db.flush()
    db.expire(user, ["permission_override"])
    return user


def _vehicle(db, person, **values):
    v = HrVehicle(keeper_id=person.id, plate="粤A" + uuid4().hex[:6].upper(), **values)
    db.add(v)
    db.flush()
    return v


def _notices(db, vehicle, channel):
    return list(db.scalars(select(SysNotify).where(
        SysNotify.msg_type == rules.NOTICE, SysNotify.ref_type == rules.REF, SysNotify.channel == channel,
        SysNotify.ref_id.startswith(f"{vehicle.id}:")).order_by(SysNotify.id)))


def test_independent_thresholds_and_boundaries(isolated_db):
    db = isolated_db
    v = _vehicle(db, _user(db), insurance_due=DAY + timedelta(days=30), inspection_due=DAY,
                 service_due=DAY - timedelta(days=1), next_service_km=10000, odometer=9500)
    alerts = {row["kind"]: row for row in rules.alerts(v, DAY)}
    assert {key: (r["state"], r["remaining"], r["unit"]) for key, r in alerts.items()} == {
        "insurance": ("upcoming", 30, "天"), "inspection": ("today", 0, "天"),
        "service": ("overdue", -1, "天"), "service_km": ("upcoming", 500, "公里")}
    assert alerts["service_km"]["due_on"] is None and alerts["service_km"]["due_km"] == 10000
    v.remind_days = v.remind_km = 0
    assert [row["kind"] for row in rules.alerts(v, DAY)] == ["inspection", "service"]
    v.odometer = 10000
    assert rules.alerts(v, DAY)[-1]["state"] == "today"
    v.odometer += 1
    assert rules.alerts(v, DAY)[-1]["state"] == "overdue"
    v.active = False
    assert rules.alerts(v, DAY) == []


def test_same_day_rescan_and_expiry_replace_upcoming_once(isolated_db, delivery, monkeypatch):
    db = isolated_db
    owner = _user(db)
    v = _vehicle(db, owner, insurance_due=DAY + timedelta(days=2))
    db.commit()
    assert JOBS["hr_vehicle_alert"].cron == {"hour": "9,16", "minute": 10}
    assert hr_vehicle_alert(db, {"notify": False})["rows"] == 0
    assert not _notices(db, v, "inapp") and not delivery.attempts
    for offset, expected in ((0, 1), (0, 1), (1, 1), (2, 2), (3, 2), (12, 2)):
        monkeypatch.setenv("FAKE_TODAY", (DAY + timedelta(days=offset)).isoformat())
        hr_vehicle_alert(db, {})
        assert len(_notices(db, v, "inapp")) == len(delivery.attempts) == expected
        assert notify.unread_count(db, build_principal(owner)) == 1
    for users, card in delivery.attempts:
        assert users == [owner.wecom_userid] and card.msg_type == "textcard"
        assert card.url.endswith(f"/hr?tab=vehicles&vehicle={v.id}")
        assert v.plate in card.content and str(v.insurance_due) in card.content and "**" not in card.content
    earlier, active = _notices(db, v, "inapp")
    p = build_principal(owner)
    assert rules.visible_ids(db, p) == {active.id}
    page = json.loads(notify.my_notifications(page=1, page_size=1, unread=True, p=p, db=db).body)["data"]
    assert page["total"] == page["unread"] == 1 and page["items"][0]["id"] == active.id
    assert page["items"][0]["link"] == f"/hr?tab=vehicles&vehicle={v.id}"
    notify.mark_read(ids=[earlier.id, active.id], p=p, db=db)
    assert notify.unread_count(db, p) == 0 and not earlier.read_status and active.read_status
    assert v.odometer == 0 and v.revision == 1


def test_actual_odometer_triggers_one_new_phase_and_renewal_clears_history(isolated_db, delivery):
    db = isolated_db
    owner = _user(db)
    v = _vehicle(db, owner, next_service_km=10000, odometer=9499)
    for reading, count in ((9499, 0), (9500, 1), (9599, 1), (9999, 1), (10000, 2), (10179, 2)):
        v.odometer = reading
        v.revision += 1
        db.commit()
        hr_vehicle_alert(db, {})
        assert len(delivery.attempts) == count and v.odometer == reading
    v.next_service_km = 15000
    db.commit()
    hr_vehicle_alert(db, {})
    assert len(delivery.attempts) == 2 and notify.unread_count(db, build_principal(owner)) == 0


@pytest.mark.parametrize("change", ["reschedule", "disable", "overdue", "reassign", "section", "account", "workbench"])
def test_stale_retry_is_terminal_and_hidden(isolated_db, delivery, monkeypatch, change):
    db = isolated_db
    owner, other = _user(db), _user(db)
    v = _vehicle(db, owner, inspection_due=DAY + timedelta(days=1))
    db.commit()
    delivery.success = False
    hr_vehicle_alert(db, {})
    record, = _notices(db, v, "wecom_app")
    assert (record.send_status, record.retry_count) == (2, 1)
    if change == "reschedule":
        v.inspection_due = DAY + timedelta(days=12)
    elif change == "disable":
        v.active = False
    elif change == "overdue":
        monkeypatch.setenv("FAKE_TODAY", str(DAY + timedelta(days=2)))
    elif change == "reassign":
        v.keeper_id = other.id
    elif change == "section":
        db.get(SysUserPermission, owner.id).sections = {"hr": ["employees"]}
    elif change == "account":
        owner.status = 2
    else:
        owner.workbench_enabled = False
    db.commit()
    delivery.success = True
    notify_service.retry_failed(db)
    db.commit()
    db.expire_all()
    assert len(delivery.attempts) == 1 and record.send_status == 2 and record.retry_count == notify_service.MAX_RETRY
    assert not rules.visible_ids(db, build_principal(owner))
    hr_vehicle_alert(db, {})
    if change in {"reschedule", "reassign", "overdue"}:
        assert len(delivery.attempts) == 2
        recipient = other if change == "reassign" else owner
        assert delivery.attempts[-1][0] == [recipient.wecom_userid]
        assert notify.unread_count(db, build_principal(recipient)) == 1
    else:
        assert len(delivery.attempts) == 1


def test_normal_retry_uses_original_card_and_never_queues_again(isolated_db, delivery):
    db = isolated_db
    v = _vehicle(db, _user(db), service_due=DAY)
    db.commit()
    delivery.success = False
    hr_vehicle_alert(db, {})
    hr_vehicle_alert(db, {})
    assert len(delivery.attempts) == 1
    delivery.success = True
    notify_service.retry_failed(db)
    db.commit()
    notify_service.retry_failed(db)
    db.commit()
    assert len(delivery.attempts) == 2 and delivery.attempts[0] == delivery.attempts[1]
    record, = _notices(db, v, "wecom_app")
    assert record.send_status == 1 and record.retry_count == 1


def test_unauthorized_keeper_never_broadcasts_but_scoped_hr_card_has_current_alerts(isolated_db, delivery):
    db = isolated_db
    keeper = _user(db, allowed=False)
    within = _user(db, scope="dept")
    outside = _user(db, "CW", scope="dept")
    manager = _user(db, "CW", scope="all")
    v = _vehicle(db, keeper, service_due=DAY, next_service_km=7500, odometer=7400)
    db.commit()
    hr_vehicle_alert(db, {})
    assert not delivery.attempts and not _notices(db, v, "inapp")
    for user, expected in [(within, 2), (outside, 0), (manager, 2), (keeper, 0)]:
        p = build_principal(user)
        p.portal = "hr"
        response = json.loads(portal.cards(p=p, db=db).body)["data"]
        cards = {card["key"]: card for card in response["cards"]}
        if user == keeper:
            assert "hr_vehicle_alerts" not in cards
            continue
        data = cards["hr_vehicle_alerts"]["data"]
        own = [r for r in data["items"] if r["to"]["query"]["vehicle"] == v.id]
        assert len(own) == expected
        assert all(v.plate in r["text"] for r in own)
        assert not rules.visible_ids(db, p)


def test_concurrent_scans_queue_only_one_pair(delivery):
    barrier = Barrier(2)
    with SessionLocal() as db:
        person = _user(db)
        v = _vehicle(db, person, insurance_due=DAY)
        user_id, vehicle_id = person.id, v.id
        db.commit()
        try:
            def run():
                with SessionLocal() as worker:
                    barrier.wait(timeout=10)
                    rules.scan(worker)
                    worker.commit()

            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: run(), range(2)))
            assert len(_notices(db, v, "inapp")) == len(_notices(db, v, "wecom_app")) == 1
            assert not delivery.attempts
        finally:
            db.execute(delete(SysNotify).where(SysNotify.user_id == user_id))
            db.execute(delete(HrVehicle).where(HrVehicle.id == vehicle_id))
            db.execute(delete(SysUserPermission).where(SysUserPermission.user_id == user_id))
            db.execute(delete(SysUser).where(SysUser.id == user_id))
            db.commit()


def test_vehicle_api_alerts_portal_inbox_and_downgrade_match(client, login, isolated_db, delivery):
    from tests.conftest import data

    db = isolated_db
    headers = login("caofang")
    owner = db.scalar(select(SysUser).where(SysUser.wecom_userid == "caofang"))
    outsider = _user(db, "CW", allowed=False)
    grant = db.get(SysUserPermission, owner.id) or SysUserPermission(user_id=owner.id)
    grant.menus, grant.buttons, grant.data_scope = ["hr", "portal"], ["hr:write"], "self"
    grant.sections = {"hr": ["vehicles"]}
    db.add(grant)
    db.commit()
    db.expire_all()
    vehicle_path = "/api/v1/hr/vehicles"
    registered = data(client.post(vehicle_path, headers=headers, json={
        "plate": "粤B" + uuid4().hex[:5].upper(), "keeper_id": owner.id,
        "inspection_due": DAY.isoformat(), "next_service_km": 8000, "odometer": 7700,
    }))
    mine = registered["id"]
    hidden = _vehicle(db, outsider, insurance_due=DAY)
    db.commit()
    hr_vehicle_alert(db, {})

    def cards():
        return {c["key"]: c["data"] for c in data(client.get("/api/v1/portal/cards", headers=headers))["cards"]}

    def inbox():
        return [r for r in data(client.get("/api/v1/notifications", headers=headers))["items"]
                if r["type"] == rules.NOTICE and r["link"].endswith(f"vehicle={mine}")]

    report = data(client.get(vehicle_path, headers=headers, params={"vehicle_id": mine}))
    assert {a["kind"] for a in report["alerts"]} == {"inspection", "service_km"}
    assert {a["vehicle_id"] for a in report["alerts"]} == {mine}
    assert client.get(vehicle_path, headers=headers, params={"vehicle_id": hidden.id}).status_code == 404
    dashboard = cards()
    assert len([a for a in dashboard["hr_vehicle_alerts"]["items"] if a["to"]["query"]["vehicle"] == mine]) == 2
    assert hidden.plate not in str(dashboard)
    assert len(inbox()) == 2

    grant.sections = {"hr": ["employees"]}
    db.commit()
    db.expire_all()
    assert client.get(vehicle_path, headers=headers).status_code == 403
    assert not inbox()
    dashboard = cards()
    assert "hr_vehicle_alerts" not in dashboard and "车辆管理" not in str(dashboard["hr_entry"])
