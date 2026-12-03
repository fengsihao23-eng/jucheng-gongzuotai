import base64
from contextlib import contextmanager
from datetime import datetime, timedelta
from io import BytesIO

import pytest
from apscheduler.triggers.cron import CronTrigger
from openpyxl import Workbook

from app.core.data_sync import SYNC_MINUTES, next_sync_at
from app.core.response import BizError
from app.core.timeutil import TZ
from app.jobs import load_all, registry
from app.services import operations_performance as service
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
    assert client.get(URL, headers=login("zhangzhenhua")).status_code == 403
    assert data(client.post(URL + "/sync", headers=admin))["changed"]
    first = data(client.get(URL, headers=admin))
    assert first["source"]["title"] == file_info(3)["file_name"] and first["source"]["poll_minutes"] == SYNC_MINUTES
    assert first["report"]["months"] == [1, 2, 3] and first["report"]["year"] == 2026
    assert first["report"]["summary"]["total"] == "450.75"
    assert [row["name"] for row in first["report"]["projects"]] == ["智慧校园", "体育综合"]
    assert first["report"]["projects"][1]["amounts"] == ["50.25"] * 3

    calls.clear()
    assert not data(client.post(URL + "/sync", headers=admin))["changed"]
    assert calls == ["disk.files.search"]  # Unchanged files only need a metadata check.

    visible_files[1], content = file_info(4), workbook(4, change=7)
    assert service.sync(db)["rows"] == 2
    report = data(client.get(URL, headers=admin))["report"]
    assert report["months"] == [1, 2, 3, 4] and report["summary"]["total"] == "608.00"
    visible_files[1], content = file_info(5), workbook(5, mismatch=True)
    assert service.sync(db)["status"] == "failed"
    stale = data(client.get(URL, headers=admin))
    assert stale["report"] == report and stale["source"]["stale"]
    authorization_expired = True
    assert service.sync(db)["status"] == "failed"
    expired = data(client.get(URL, headers=admin))
    assert expired["source"]["authorization_required"] and expired["report"] == report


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
    for job in sync_jobs.values():
        trigger = CronTrigger(timezone=TZ, **job.cron)
        first = trigger.get_next_fire_time(None, start)
        assert trigger.get_next_fire_time(first, first) - first == timedelta(hours=2)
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
