from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace

from openpyxl import load_workbook
from sqlalchemy import select

from app.core.security import create_jwt
from app.core.timeutil import utcnow
from app.models import SysNotify, SysUser, SysUserPermission
from app.services import hikvision_monitor as monitor, notify_service

BASE = "/api/v1/technical-orders/hikvision"


def user(db, account, name):
    staff = SysUser(wecom_userid=account, name=name)
    db.add(staff)
    db.flush()
    db.add(SysUserPermission(user_id=staff.id, menus=["technical_orders"], buttons=[], data_scope="self"))
    db.commit()
    return staff


def auth(user):
    return {"Authorization": "Bearer " + create_jwt(user.id)[0]}


def item(code, state, recording="", name="巡检点位"):
    return {"code": code, "online": state, "recording": recording,
            "name": name, "region": "阳江市教育局一键报警平台/测试区域",
            "ip": "192.0.2.20", "collectedAt": "2026-12-25T09:15:00+08:00"}


def patrol(db, when, candidates, recording=()):
    notices = monitor.apply_poll(db, {
        "camera": {"records": candidates}, "encoder": {"records": [item("device", "0")]},
        "unrecorded": {"records": list(recording)},
    }, seen_at=when)
    db.commit()
    return notices


def test_live_status_notifications_permissions_and_spreadsheet(client, db, login, monkeypatch, hikvision_test_scope):
    admin = login("admin")
    member = user(db, "hikvision-test-member", "巡检接收人")
    outside = user(db, "hikvision-test-outsider", "未加入巡检")
    assert client.get(BASE + "/report.xlsx").status_code == 401
    assert client.get(BASE, headers=auth(outside)).status_code == 403
    assert client.post(BASE + "/participants", headers=auth(member), json={"user_id": member.id}).status_code == 403
    options = client.get(BASE + "/participant-options", headers=admin, params={"keyword": member.name}).json()["data"]
    assert [person["id"] for person in options] == [member.id]
    for _ in range(2):
        assert client.post(BASE + "/participants", headers=admin, json={"user_id": member.id}).status_code == 200
    info = client.get(BASE, headers=auth(member)).json()["data"]
    assert info["member_count"] == 1 and not info["can_manage"]
    assert info["feeds"]["camera"]["state"] == "waiting"

    now = utcnow()
    camera = "000123456789012345678"
    recorded = item("nvr-feed", "1", "0", "=1+2")
    assert patrol(db, now, [item(camera, "0"), recorded], [recorded]) == []
    assert patrol(db, now + timedelta(seconds=1), [item(camera, "0"), recorded], [recorded]) == []
    assert patrol(db, now + timedelta(seconds=2), [item(camera, "1"), recorded], [recorded]) == []
    queued = patrol(db, now + timedelta(seconds=3), [item(camera, "0"), recorded], [recorded])
    assert len(queued) == 1
    notice = db.get(SysNotify, queued[0])
    assert notice.user_id == member.id and notice.link == monitor.LINK
    assert all(phrase in notice.content for phrase in ("视频监控点离线 1 个", "录像机设备离线 1 个", "未录制监控点 1 个"))
    sent = []
    monkeypatch.setattr(notify_service, "get_wecom", lambda: SimpleNamespace(
        send_app_message=lambda users, message: sent.append((users, message)) or SimpleNamespace(ok=True, invalid_users=[])))
    assert notify_service.deliver_pending(db, queued) == 1
    db.commit()
    assert len(sent) == 1 and sent[0][0] == [member.wecom_userid] and sent[0][1].msg_type == "textcard"

    response = client.get(BASE + "/report.xlsx", headers=auth(member))
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    book = load_workbook(BytesIO(response.content))
    assert book.sheetnames == ["巡检明细", "巡检状态", "当前离线", "离线历史", "未录制"]
    assert book["未录制"]["A2"].value == "=1+2" and book["未录制"]["A2"].data_type == "s"
    assert camera in [row[6] for row in book["离线历史"].iter_rows(min_row=2, values_only=True)]
    assert book["未录制"].freeze_panes == "A2"

    failure = {"camera": {"error": "网络中断"}, "encoder": {"records": [item("device", "0")]},
               "unrecorded": {"records": [item("device", "0", "0")]}}
    assert monitor.apply_poll(db, failure, seen_at=now + timedelta(seconds=4)) == []
    db.commit()
    summary = client.get(BASE, headers=auth(member)).json()["data"]
    assert summary["feeds"]["camera"]["state"] == "failed" and summary["feeds"]["camera"]["offline"] == 1
    assert summary["feeds"]["unrecorded"]["state"] == "failed"
    assert summary["history_count"] == 1
    unrecorded = client.get(BASE + "/records", headers=auth(member), params={"category": "unrecorded"}).json()["data"]
    assert unrecorded["total"] == 1 and unrecorded["items"][0]["asset_code"] == "nvr-feed"
    combined = client.get(BASE + "/records", headers=auth(member), params={"category": "all", "size": 100}).json()["data"]
    assert {row["category"] for row in combined["items"]} == {"current", "history", "unrecorded"}
    unclaimed = client.get(BASE + "/records", headers=auth(member), params={
        "category": "all", "claim": "unclaimed"}).json()["data"]
    assert all(row["category"] != "unrecorded" for row in unclaimed["items"])

    assert client.delete(BASE + f"/participants/{member.id}", headers=admin).status_code == 200
    assert client.get(BASE + "/report.xlsx", headers=auth(member)).status_code == 403
    assert patrol(db, now + timedelta(seconds=5), [item(camera, "0"), item("new", "0")]) == []
    assert len(list(db.scalars(select(SysNotify).where(SysNotify.msg_type == monitor.NOTICE)))) == 2
