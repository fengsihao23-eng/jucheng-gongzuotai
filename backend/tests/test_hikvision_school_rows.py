from datetime import timedelta
from io import BytesIO

from openpyxl import load_workbook
from sqlalchemy import delete

from app.core.timeutil import utcnow
from app.models import HikvisionFeed, HikvisionIncident, HikvisionSchoolScope
from app.services import hikvision_monitor as monitor, hikvision_school_scope as scope
from app.services.hikvision_school_rows import SchoolIndex, school_rows
from tests.test_hikvision_monitor import BASE
from tests.test_hikvision_school_scope import item, ledger


def test_school_summary_download_and_legacy_duration(client, db, login):
    admin = login("admin")
    now = utcnow().replace(microsecond=0)
    start = now - timedelta(days=2, hours=6)
    changed = start.astimezone(monitor.TZ) - timedelta(hours=1, seconds=14)
    for model in (HikvisionFeed, HikvisionIncident, HikvisionSchoolScope):
        db.execute(delete(model))
    active, _ = scope.publish(db, ledger(), "全量.xlsx", "demo")
    db.flush()
    existing = {k: v for k, v in active.identities.items() if k != "schools"}
    active.identities = existing
    db.flush()
    active, updated = scope.publish(db, ledger(), "全量.xlsx", "demo")
    assert updated and len(active.identities["schools"]) == 1
    records = {
        "camera": {"records": [
            {**item("c", "0", "金龙学校后门", "192.0.2.2/192.0.2.22"), "statusDurationTime": "2天6.65小时",
             "chgTimeStr": changed.strftime("%Y-%m-%d %H:%M:%S")},
            item("closed", "0", "江城区金龙学校", "192.0.2.1"),
        ]},
        "encoder": {"records": [
            {**item("r", "0", "金龙学校后门录像机", "192.0.2.22"),
             "collectedAt": now.isoformat() + "|2天6.65小时"},
            {**item("a", "0", "金龙学校后门报警盒", "192.0.2.42"), "statusDurationTime": "2天6.67小时"},
        ]},
        "unrecorded": {"records": []},
    }

    def poll(when):
        monitor.apply_poll(db, records, seen_at=when, send_notifications=False)
        db.commit()

    def page(**params):
        resp = client.get(BASE + "/schools", params=params, headers=admin)
        assert resp.status_code == 200
        return resp.json()["data"]

    try:
        poll(start)
        poll(now)
        assert client.get(BASE + "/schools").status_code == 401
        result = page(keyword="192.0.2.22")
        assert result["total"] == 1
        row = result["items"][0]
        assert (row["school_name"], row["platform_name"]) == ("江城区金龙学校后门", "金龙学校后门")
        assert row["region"] == "江城区" and row["offline_count"] == 3
        assert row["camera_ip"] == "192.0.2.2" and row["recording_status"] == "—"
        assert row["duration"] == "摄像头 2天6.65小时\n录像机 2天6.65小时\n报警盒 2天6.67小时"
        assert row["found_at"] == changed.isoformat()
        assert row["device_durations"] == {"camera": "2天6.65小时", "recorder": "2天6.65小时", "alarm_box": "2天6.67小时"}
        assert len(row["events"]) == 3
        recorder = page(device_type="recorder", category="current")["items"][0]
        assert recorder["found_at"] == row["found_at"]
        assert len(recorder["events"]) == 1 and recorder["duration"] == "2天6.65小时"
        assert page(keyword="金龙学校后门")["total"] == 1
        resp = client.get(BASE + "/report.xlsx", headers=admin)
        assert resp.status_code == 200
        with BytesIO(resp.content) as stream:
            book = load_workbook(stream)
            sheet = book.active
            assert sheet.title == "巡检明细" and sheet.max_row == 2
            assert [c.value for c in sheet[1]] == [
                "所在区域", "学校名称（底表）", "学校名称（平台）", "摄像头IP", "录像机IP", "报警盒IP",
                "摄像头状态", "录像机状态", "报警盒状态", "离线数量", "录制状态", "首次发现时间", "持续时间"]
            assert [c.value for c in sheet[2]][3:11] == [
                "192.0.2.2", "192.0.2.22", "192.0.2.42", "离线", "离线", "离线", 3, "—"]
            assert sheet["M2"].value == row["duration"]
            assert sheet["L2"].value == changed.replace(tzinfo=None)
            book.close()
        ids = recorder["workflow"]["incident_ids"]
        assert len(ids) == 3 and ids == sorted(event["id"] for event in row["events"])
        assert recorder["workflow"]["can_change"]

        def update(status, targets=ids, expected=None):
            return client.patch(BASE + "/records/workflow/batch", headers=admin,
                                json={"incident_ids": targets, "status": status, "expected_recovery_at": expected})

        for status in ("ordered", "claimed"):
            result = update(status).json()["data"]
            assert result["updated_ids"] == ids and result["operator"] and result["at"]
            assert update(status).json()["data"]["updated"] == 0
            assert page(claim=status)["total"] == 1
            counts = client.get(BASE, headers=admin).json()["data"]["workflow_status_counts"]
            assert counts[status] == 1
        claimed = page()["items"][0]["workflow"]
        assert claimed["claimed_by"] == result["operator"] and claimed["claimed_at"]
        assert update("recovered").json()["data"]["updated"] == 3
        assert page()["total"] == page(category="current")["total"] == 0
        history = page(category="history")
        assert history["total"] == page(claim="recovered")["total"] == 1
        closed = history["items"][0]
        assert closed["workflow"]["can_undo"] and not closed["workflow"]["can_change"]
        assert [step["action"] for step in closed["process"]] == ["首次发现", "已下单", "已接单", "人工恢复"]
        assert client.get(BASE, headers=admin).json()["data"]["history_count"] == 1
        archived_book = load_workbook(BytesIO(client.get(BASE + "/report.xlsx?category=history", headers=admin).content))
        assert archived_book.active.title == "历史事件" and archived_book.active.max_row == 2
        assert "人工恢复" in archived_book.active["K2"].value and archived_book["当前离线"].max_row == 1
        assert archived_book["离线历史"].max_row == 4
        for status in ("ordered", "unclaimed", "unrecovered"):
            assert update(status).status_code == 409
        assert client.patch(f"{BASE}/records/{ids[0]}/workflow", headers=admin,
                            json={"field": "claimed", "value": False}).status_code == 409
        assert client.patch(f"{BASE}/records/{ids[0]}/claim", headers=admin, json={"claimed": True}).status_code == 404
        ts = closed["recovered_at"]
        assert update("unrecovered", ids[:1], ts).status_code == 409
        assert update("unrecovered", expected=ts).status_code == 200
        assert page(category="history")["total"] == 0 and page(claim="claimed")["total"] == 1
        assert update("recovered").status_code == 200
        assert update("unrecovered", expected=ts).status_code == 409
        closed = page(category="history")["items"][0]
        assert any(step["action"] == "撤回恢复" for step in closed["process"])
        assert update("unrecovered", expected=closed["recovered_at"]).status_code == 200
        for status in ("unclaimed", "un_ordered"):
            assert update(status).json()["data"]["updated"] == 3
        # A claim made before the grouping change represents the point once.
        assert update("claimed", ids[:1]).status_code == 200
        assert page(claim="claimed")["items"][0]["workflow"]["claimed"]
        assert page(claim="unclaimed")["total"] == 0
        assert update("unclaimed").json()["data"]["updated"] == 1
        response = client.get(BASE + "/report.xlsx", params={"keyword": "不存在的学校"}, headers=admin)
        assert load_workbook(BytesIO(response.content)).active.max_row == 1
        records["camera"]["records"][0].pop("statusDurationTime")
        records["camera"]["records"][0].pop("chgTimeStr")
        poll(now + timedelta(minutes=2))
        assert page()["duration_notice"]
        assert page()["items"][0]["found_at"] == changed.isoformat()
        assert page(device_type="camera")["items"][0]["duration"] == "2天6.65小时"
        assert monitor.supplement_platform_readings(db, {
            "camera": {"records": [{**records["camera"]["records"][0], "statusDurationTime": "2天6.72小时"}]}
        }, now + timedelta(minutes=3))["camera"] == 1
        db.commit()
        assert page(device_type="camera")["items"][0]["duration"] == "2天6.72小时"
        records["camera"]["records"][0].update(online="1", recording="0")
        records["unrecorded"]["records"] = [records["camera"]["records"][0]]
        poll(now + timedelta(minutes=4))
        still_open = page()["items"][0]["workflow"]
        assert len(still_open["incident_ids"]) == 2 and not still_open["recovered"]
        assert update("ordered").status_code == 409
        assert update("ordered", still_open["incident_ids"]).json()["data"]["updated"] == 2
        unrecorded = page(category="unrecorded")["items"][0]
        assert unrecorded["found_at"] is None
        assert unrecorded["duration"] == "—" and unrecorded["offline_count"] == 2
        assert unrecorded["camera_status"] == "在线" and unrecorded["recording_status"] == "未录制"
        assert not page(category="current", device_type="camera")["items"]
        records["camera"]["records"][0].update(online="0", recording="")
        records["unrecorded"]["records"] = []
        records["encoder"]["records"][1]["online"] = "-1"
        poll(now + timedelta(minutes=6))
        row = school_rows(db)[0]
        assert row["offline_count"] == 2 and row["alarm_box_status"] == "—"
        assert "2天6.72小时" not in row["duration"]
        for item_reading in (*records["camera"]["records"], *records["encoder"]["records"]):
            item_reading["online"] = "1"
        poll(now + timedelta(minutes=8))
        assert page()["total"] == 0
        history = page(category="history")
        assert history["total"] == 2
        assert all(r["workflow"]["recovered"] and not r["workflow"]["can_change"]
                   and not r["workflow"]["can_undo"] for r in history["items"])
        assert update("unrecovered", expected=history["items"][0]["recovered_at"]).status_code == 409
        records["camera"]["records"][0]["online"] = "0"
        poll(now + timedelta(minutes=10))
        new = page()["items"][0]["workflow"]
        assert len(new["incident_ids"]) == 1 and not new["ordered"] and not new["recovered"]
        assert page(category="history")["total"] == 2
        assert update("recovered", new["incident_ids"]).status_code == 200
        records["camera"]["records"][0]["online"] = "1"
        poll(now + timedelta(minutes=12))
        final = page(category="history")
        assert final["total"] == 3
        case = next(r for r in final["items"] if r["workflow"]["incident_ids"] == new["incident_ids"])
        assert not case["workflow"]["can_undo"]
        assert update("unrecovered", new["incident_ids"], case["recovered_at"]).status_code == 409
    finally:
        db.rollback()
        for model in (HikvisionFeed, HikvisionIncident, HikvisionSchoolScope):
            db.execute(delete(model))
        db.commit()


def test_no_ambiguous_name_or_cross_device_fallback():
    _, ids = scope.parse_workbook(ledger())
    school = ids["schools"][0]
    second = {**school, "ips": {"camera": "192.0.2.80"}}
    index = SchoolIndex([school, second])
    assert index.match("camera", school["name"], "192.0.2.80") == (1, "camera")
    assert index.match("camera", school["name"], "192.0.2.99") is None
    assert index.match("camera", school["name"], "192.0.2.22") is None
    assert index.match("camera", school["name"], "无") is None


def test_platform_times_use_their_own_fields_across_windows_versions():
    t = "2026-12-31T17:45:11+08:00"
    changed = "2026-12-31 09:39:14"
    device = item("c1", "0", "示例幼儿园", "192.0.2.2")
    native = dict(device, collectedAt=t, statusDurationTime="8.09小时", chgTimeStr=changed)
    legacy = dict(device, collectedAt=f"{t}|8.09小时|{changed}")
    row = monitor._query_records([native])["c1"]
    assert row == monitor._query_records([legacy])["c1"]
    assert row["platform_changed_at"].isoformat() == "2026-12-31T09:39:14+08:00"
    assert row["platform_at"].isoformat() == t
    assert row["platform_duration"] == "8.09小时"
    early = monitor._snapshot("camera", row, None, utcnow())
    old = monitor._query_records([dict(device, collectedAt=t)])["c1"]
    preserved = monitor._snapshot("camera", old, early, utcnow())
    assert preserved["platform_changed_at"] == early["platform_changed_at"]
    assert preserved["platform_duration"] == early["platform_duration"] and preserved["duration_cached"]
    new_state = monitor._snapshot("camera", dict(old, online="1"), preserved, utcnow())
    assert not new_state.get("platform_changed_at") and not new_state.get("platform_duration")
    changed_again = monitor._snapshot("camera", dict(old, platform_changed_at=utcnow()), preserved, utcnow())
    assert not changed_again.get("platform_duration")
    assert monitor._query_records([dict(device, collectedAt=t + "|8.09小时")])["c1"]["platform_changed_at"] is None
