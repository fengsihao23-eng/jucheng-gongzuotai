import base64
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from apscheduler.triggers.cron import CronTrigger
from openpyxl import Workbook
from sqlalchemy import delete, select

from app.core.data_sync import next_sync_at
from app.core.deps import Principal
from app.core.response import BizError
from app.core.timeutil import TZ
from app.jobs import load_all, registry
from app.models import OpsDailyReceipt, OpsMember, OpsProject, SysDict, SysUser
from app.services import operations_daily_income as daily, operations_performance as service
from tests.conftest import data
from tests.test_business_workbook import source_only  # noqa: F401

URL = "/api/v1/business-workbook/contracts/operations-performance"


def workbook(months, change=0, mismatch=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "总体业绩"
    sheet.append([None, None, None, None, "计入月份"])
    sheet.append(["项目类型", "区域", "实际跟进", "项目性质", *(f"{m}月" for m in range(1, 13)), "总计"])
    first = [100 + (change if m == months else 0) if m <= months else 0 for m in range(1, 13)]
    second = [50.25 if m <= months else 0 for m in range(1, 13)]
    amounts = [a + b for a, b in zip(first, second, strict=True)]
    sheet.append(["单个项目", None, None, None, *([999999] * 12), 11999988])
    sheet.append(["运营项目", None, None, None, *amounts, sum(amounts) + mismatch])
    sheet.append([None, "-", None, None, *amounts, sum(amounts)])
    sheet.append([None, None, "智慧校园", None, *first, sum(first)])
    sheet.append([None, None, None, "细项", *first, sum(first)])
    sheet.append([None, None, "体育综合", None, *second, sum(second)])
    sheet.append(["总计", None, None, None, *([1234567] * 12), 14814804])
    book.create_sheet("运营业绩")["A1"] = "其他口径"
    with BytesIO() as buffer:
        book.save(buffer)
        return buffer.getvalue()


def file_info(month, *, folder=service.FOLDER, stamp="2026-12-03 09:00:00"):
    name = f"2026年市场部业绩月统计（1-{month}月）.xlsx"
    return {"id": f"cumulative-{month}", "type": "file", "file_name": name, "space_id": "market-shared-space",
            "path": f"{folder}/{month}月份业绩/{name}", "file_size": 125000, "update_time": stamp}


def test_latest_cumulative_report_selects_folder_publishes_and_retains_good_data(db, source_only, client, login, monkeypatch):
    source, _ = source_only
    source.config = {**source.config, "binding_id": "bound-market-robot"}
    db.commit()
    visible_files = [file_info(2), file_info(3), file_info(12, folder="其他共享库/市场业绩明细报表")]
    content = workbook(3)
    authorization_expired = False
    calls = []

    @contextmanager
    def bound(actor, binding_id):
        assert actor.id == source.config["reader_id"] and binding_id == "bound-market-robot"

        def fetch(method, payload):
            calls.append(method)
            if authorization_expired:
                raise BizError(40301, "微盘权限待续期", data={"authorization_url": "https://work.weixin.qq.com/sample"})
            if method == "disk.files.search":
                assert payload["keywords"] == [service.KEYWORD]
                return {"files": visible_files}
            if method == "disk.files.get":
                return {"file": next(file for file in visible_files if file["id"] == payload["file_id"])}
            assert method == "disk.files.download" and payload == {"file_id": visible_files[1]["id"]}
            return {"file_content": base64.b64encode(content).decode()}

        yield {"user_id": actor.id}, fetch

    monkeypatch.setattr(service.reader, "_request", bound)
    admin = login("admin")
    assert client.post(URL + "/sync", headers=login("zhangzhenhua")).status_code == 403
    assert data(client.post(URL + "/sync", headers=admin))["changed"]
    first = service._state(db, source)
    assert first["file"]["file_name"] == file_info(3)["file_name"]
    assert first["report"]["months"] == [1, 2, 3] and first["report"]["year"] == 2026
    assert first["report"]["summary"]["total"] == "450.75"
    assert [row["name"] for row in first["report"]["projects"]] == ["智慧校园", "体育综合"]
    assert first["report"]["projects"][1]["amounts"] == ["50.25"] * 3

    calls.clear()
    assert not data(client.post(URL + "/sync", headers=admin))["changed"]
    assert calls == ["disk.files.search"]  # Unchanged files only need a metadata check.

    visible_files[1], content = file_info(4), workbook(4, change=7)
    assert service.sync(db)["rows"] == 2
    report = service._state(db, source)["report"]
    assert report["months"] == [1, 2, 3, 4] and report["summary"]["total"] == "608.00"
    visible_files[1], content = file_info(5), workbook(5, mismatch=True)
    assert service.sync(db)["status"] == "failed"
    stale = service._state(db, source)
    assert stale["report"] == report and stale["last_error"]
    authorization_expired = True
    assert service.sync(db)["status"] == "failed"
    expired = service._state(db, source)
    assert expired["authorization_url"] and expired["report"] == report


def test_monthly_performance_uses_project_daily_receipts_and_scope(db, client, login):
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    member = db.scalar(select(SysUser).where(SysUser.wecom_userid == "xiekai"))
    english = OpsProject(name="英语听说", owner_id=admin.id)
    other = OpsProject(name="日收入汇总测试项目", owner_id=admin.id)
    removed = OpsProject(name="已删除收入测试项目", owner_id=admin.id, status="deleted")
    db.add_all((english, other, removed))
    db.flush()
    ids = (english.id, other.id, removed.id)
    db.add(OpsMember(project_id=english.id, user_id=member.id, role="viewer"))
    receipts = [
        (english, "bank", date(2026, 1, 1), "10.10"),
        (english, "bank", date(2026, 3, 2), "200.55"),
        (english, "xiyou", date(2026, 3, 7), "26.66"),
        (english, "qr", date(2026, 4, 5), "999.00"),
        (other, "qr", date(2026, 3, 2), "40.04"),
        (other, "bank", date(2025, 12, 2), "1000.00"),
        (removed, "bank", date(2026, 3, 2), "500.00"),
        (english, "bank", date(2026, 3, 2), "200.55"),
        (english, "bank", date(2026, 4, 5), "1000.00"),
    ]
    for index, (project, kind, day, value) in enumerate(receipts, 1):
        label = "英语听说 C 端收费" if project == english and kind == "bank" else project.name
        db.add(OpsDailyReceipt(project_id=project.id, received_on=day, amount=Decimal(value),
                               source=kind, sheet_id=f"monthly-test-{project.id}", sheet_name="验收原表",
                               source_row=index, fingerprint=str(index), project_label=label, memo=""))
    db.add(OpsDailyReceipt(project_id=english.id, received_on=date(2026, 4, 6), amount=Decimal("2600.00"),
                           source="bank", sheet_id=f"monthly-test-{english.id}", sheet_name="验收原表",
                           source_row=10, fingerprint="equipment", project_label="英语听说考场设备采购", memo=""))
    key = str(english.id)
    daily.dict_service.put(db, daily.EXCLUSIONS, key, [
        {"source": "bank", "sheet_id": f"monthly-test-{key}", "fingerprint": "8"},
        {"source": "bank", "sheet_id": f"monthly-test-{key}", "fingerprint": "9"},
    ])
    db.commit()
    try:
        headers = login("admin")
        assert client.get(URL).status_code == 401
        project_url = f"/api/v1/operations/{english.id}/income"
        monthly = data(client.get(project_url + "/operations-performance", headers=headers))["report"]
        march = data(client.get(project_url + "/daily-receipts?month=2026-03", headers=headers))
        detail = data(client.get(project_url + "/daily-receipts?month=2026-03&day=2026-03-02", headers=headers))["details"]
        assert detail["count"] == 1 and detail["items"][0]["row"] == 2
        assert "2026-04" not in march["months"]
        assert march["count"] == 2
        assert monthly["year"] == 2026 and monthly["months"] == [1, 2, 3]
        assert monthly["summary"] == {"name": "英语听说", "amounts": ["10.10", "0.00", march["totals"]["total"]], "total": "237.31"}
        overview = data(client.get(URL, headers=headers))["report"]
        assert overview["summary"]["amounts"] == ["10.10", "0.00", "267.25"]
        assert overview["summary"]["total"] == "277.35"
        assert overview["projects"][0] == monthly["summary"]

        scoped = Principal(member, [], menus={"contracts", "operations"})
        limited = daily.monthly_performance(db, scoped)["report"]
        assert limited["projects"] == [monthly["summary"]]
        assert limited["summary"]["total"] == monthly["summary"]["total"]
    finally:
        db.execute(delete(SysDict).where(SysDict.dict_type == daily.EXCLUSIONS, SysDict.dict_key == key))
        db.execute(delete(OpsDailyReceipt).where(OpsDailyReceipt.project_id.in_(ids)))
        db.execute(delete(OpsMember).where(OpsMember.project_id.in_(ids)))
        db.execute(delete(OpsProject).where(OpsProject.id.in_(ids)))
        db.commit()


def test_paused_online_income_is_zero_in_details_and_rollup(db, client, login, monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", "2026-12-17")
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    projects = [OpsProject(name=name, owner_id=admin.id) for name in ("阳光饭堂", "OA无纸化办公")]
    db.add_all(projects)
    db.flush()
    for p in projects:
        db.add(OpsDailyReceipt(project_id=p.id, received_on=date(2026, 12, 16), amount=Decimal("500.00"),
                               source="bank", sheet_id=f"paused-{p.id}", sheet_name="2026",
                               source_row=5, fingerprint="test", project_label=p.name, memo=""))
    db.commit()
    try:
        headers = login("admin")
        for p in projects:
            endpoint = f"/api/v1/operations/{p.id}/income"
            daily_view = data(client.get(endpoint + "/daily-receipts?month=2026-12&day=2026-12-16", headers=headers))
            assert daily_view["source"]["paused"]
            assert daily_view["totals"] == {"bank": "0.00", "qr": "0.00", "total": "0.00"}
            assert not daily_view["details"]["items"]
            monthly = data(client.get(endpoint + "/operations-performance", headers=headers))["report"]
            assert monthly["summary"]["total"] == "0.00" and monthly["months"][-1] == 12
        report = data(client.get(URL, headers=headers))["report"]
        assert report["summary"]["total"] == "0.00"
        assert {r["name"]: r["total"] for r in report["projects"]} == {"阳光饭堂": "0.00", "OA无纸化办公": "0.00"}
        assert len(db.scalars(select(OpsDailyReceipt).where(OpsDailyReceipt.project_id.in_([p.id for p in projects]))).all()) == 2
    finally:
        ids = [p.id for p in projects]
        db.execute(delete(OpsDailyReceipt).where(OpsDailyReceipt.project_id.in_(ids)))
        db.execute(delete(OpsProject).where(OpsProject.id.in_(ids)))
        db.commit()


def test_latest_report_rejects_future_placeholders_with_values():
    with pytest.raises(BizError, match="超出文件名"):
        service.parse_report(workbook(4), file_info(3)["file_name"])


def test_data_sync_jobs_use_two_hour_slots_and_skip_duplicate_fetches(db, monkeypatch):
    load_all()
    sync_jobs = {name: job for name, job in registry.JOBS.items() if job.automatic_sync}
    assert {"contracts_workbook_sync", "operations_performance_sync", "approval_reconcile", "wecom_submission_sync",
            "receivables_source_sync", "wecom_module_sync", "wecom_addressbook_sync", "lemoncloud_sync"} <= sync_jobs.keys()
    assert registry.JOBS["notify_retry"].automatic_sync is False and registry.JOBS["oa_journal_sync"].cron is None
    start = datetime(2026, 12, 3, 22, 0, tzinfo=TZ)
    for name, job in sync_jobs.items():
        trigger = CronTrigger(timezone=TZ, **job.cron)
        first = trigger.get_next_fire_time(None, start)
        expected = timedelta(minutes=5) if name == "operations_daily_income_retry" else timedelta(hours=2)
        assert trigger.get_next_fire_time(first, first) - first == expected
    assert next_sync_at(start + timedelta(minutes=45, seconds=1), 45).hour == 0

    calls = []
    current = start
    monkeypatch.setattr(registry, "utcnow", lambda: current)
    job = sync_jobs["operations_performance_sync"]
    monkeypatch.setattr(job, "func", lambda *_args: calls.append(current) or {"status": "failed"})
    assert registry.run_job(job.name, db=db).status == "failed"
    assert registry.run_job(job.name, db=db).status == "skipped"
    assert registry.run_job(job.name, trigger="manual", db=db).status == "failed"
    current += timedelta(hours=2)
    assert registry.run_job(job.name, db=db).status == "failed"
    assert len(calls) == 3
