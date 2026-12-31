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
            {**item("c", "0", "金龙学校后门", "192.0.2.2/192.0.2.22"), "statusDurationTime": "2天6.65小时"},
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
        assert row["found_at"] == start.astimezone(monitor.TZ).isoformat()
        assert len(row["events"]) == 3
        recorder = page(device_type="recorder", category="current")["items"][0]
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
            assert sheet["L2"].value == start.astimezone(monitor.TZ).replace(tzinfo=None)
            book.close()
        ids = recorder["workflow"]["incident_ids"]
        assert len(ids) == 3 and ids == sorted(event["id"] for event in row["events"])
        assert recorder["workflow"]["can_change"]

        def update(status, targets=ids):
            return client.patch(BASE + "/records/workflow/batch", headers=admin,
                                json={"incident_ids": targets, "status": status})

        for status in ("ordered", "claimed", "recovered", "unrecovered", "unclaimed", "un_ordered"):
            assert update(status).json()["data"]["updated"] == 3
            assert update(status).json()["data"]["updated"] == 0
            assert page(claim=status)["total"] == 1
            counts = client.get(BASE, headers=admin).json()["data"]["workflow_status_counts"]
            assert counts[status] == 1
        # A claim made before the grouping change represents the point once.
        assert update("claimed", ids[:1]).status_code == 200
        assert page(claim="claimed")["items"][0]["workflow"]["claimed"]
        assert page(claim="unclaimed")["total"] == 0
        assert update("unclaimed").json()["data"]["updated"] == 1
        response = client.get(BASE + "/report.xlsx", params={"keyword": "不存在的学校"}, headers=admin)
        assert load_workbook(BytesIO(response.content)).active.max_row == 1
        records["camera"]["records"][0].pop("statusDurationTime")
        poll(now + timedelta(minutes=2))
        assert page()["duration_notice"]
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
        history = page()["items"][0]["workflow"]
        assert history["recovered"] and not history["can_change"] and not history["incident_ids"]
        records["camera"]["records"][0]["online"] = "0"
        poll(now + timedelta(minutes=10))
        new = page()["items"][0]["workflow"]
        assert len(new["incident_ids"]) == 1 and not new["ordered"] and not new["recovered"]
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
