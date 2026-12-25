from copy import deepcopy
from datetime import datetime
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

import pytest
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import delete, select

from app.core.timeutil import TZ
from app.jobs import registry
from app.models import SysNotify, SysUser, WorkbookCollectionProgress, WorkbookCollectionReminder
from app.services import collection_reminders as reminders
from tests.conftest import collection_menu, data
from tests.test_business_workbook import sales_row, source_only  # noqa: F401
from tests.test_contract_workbook import older, sales
from tests.test_workbook_reports_and_execution import rich_workbook  # noqa: F401

BASE = "/api/v1/business-workbook/collections"


@pytest.fixture
def reminder_source(db, rich_workbook):
    yield rich_workbook
    db.execute(delete(SysNotify).where(SysNotify.ref_type == reminders.REF))
    db.execute(delete(WorkbookCollectionReminder).where(WorkbookCollectionReminder.workbook_id == rich_workbook[0].id))
    db.commit()


def settings(client, login, db, reminder_source, cadence="daily"):
    wb, worker = reminder_source
    admin = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "admin"))
    path = BASE + "/items/sales-sheet/3"
    body = {"revision": wb.revision, "recipient_id": worker.id, "cadence": cadence, "due_on": "2026-11-17",
            "manager_ids": [admin], "expected_revision": 0}
    result = data(client.put(path + "/reminder", headers=login("admin"), json=body))
    return path, body, result["rule"]


@pytest.mark.parametrize("cadence,expected", [("daily", "2026-11-19"), ("weekly", "2026-11-25")])
def test_overdue_nodes_notify_once_and_feedback_rolls_deadline(client, login, db, reminder_source, cadence, expected):
    path, body, rule = settings(client, login, db, reminder_source, cadence)
    assert rule["overdue"]
    listed = data(client.get(BASE + "/reminders/overdue", headers=login("admin")))["items"]
    assert len(listed) == 1 and listed[0]["overdue_days"] == 1
    assert reminders.scan(db)["rows"] == 2
    db.commit()
    assert reminders.scan(db)["rows"] == 0
    notices = list(db.scalars(select(SysNotify).where(SysNotify.msg_type == reminders.NOTICE)))
    assert len(notices) == 4 and all(reminders.eligible(db, n) for n in notices)
    rule_row = db.get(WorkbookCollectionReminder, rule["id"])
    rule_row.updated_at = datetime(2026, 11, 17, 8, tzinfo=TZ)
    db.add(WorkbookCollectionProgress(request_id=rule["request_id"], author_id=body["recipient_id"], stage="awaiting",
           content="负责人已反馈进展与节点", expected_on=None, created_at=datetime(2026, 11, 18, 10, tzinfo=TZ)))
    db.commit()
    view = data(client.get(path + "/execution", headers=login("admin")))["reminder"]["rule"]
    assert view["next_due_on"] == expected and not view["overdue"]
    assert not reminders.scan(db)["rows"]
    assert all(not reminders.eligible(db, n) for n in notices)


def test_sporadic_owner_progress_advances_feedback_deadline_once(client, login, db, reminder_source):
    wb, _ = reminder_source
    sheets = deepcopy(wb.sheets)
    for row in sheets[0]["rows"]:
        row["cells"].insert(13, {1: "小额零星回款", 3: 500}.get(row["row"]))
    wb.sheets = sheets
    db.commit()
    path, _, rule = settings(client, login, db, reminder_source)
    db.get(WorkbookCollectionReminder, rule["id"]).updated_at = datetime(2026, 11, 17, 8, tzinfo=TZ)
    db.commit()
    endpoint = "/api/v1/record-followups/workbook-sporadic/3"
    params = {"revision": wb.revision, "sheet": "sales-sheet"}
    headers = login("xiekai")
    initial = data(client.get(endpoint, headers=headers, params=params))
    data(client.post(endpoint, headers=headers, params=params, json={
        "action": "progress", "status": "doing", "content": "已联系学校", "client_id": str(uuid4()),
        "expected_progress": initial["progress_revision"],
    }))
    actual = data(client.get(path + "/execution", headers=login("admin")))
    assert actual["latest"]["content"] == "已联系学校"
    assert actual["reminder"]["rule"]["next_due_on"] == "2026-11-19"
    assert actual["pending_request"] is not None
    assert not reminders.scan(db)["rows"]


def test_reminder_revision_permissions_and_paid_source_stop_delivery(client, login, db, reminder_source):
    path, body, rule = settings(client, login, db, reminder_source)
    assert client.put(path + "/reminder", headers=login("admin"), json=body).status_code == 409
    assert client.put(path + "/reminder", headers=login("xiekai"), json={**body, "expected_revision": 1}).status_code == 403
    reminders.scan(db)
    db.commit()
    wb, _ = reminder_source
    changed = [dict(s) for s in wb.sheets]
    changed[0] = {**changed[0], "rows": [{**r, "cells": [*r["cells"]]} for r in changed[0]["rows"]]}
    row = next(r for r in changed[0]["rows"] if r["row"] == 3)
    row["cells"][9] = 0
    wb.sheets = changed
    db.commit()
    assert data(client.get(BASE + "/reminders/overdue", headers=login("admin")))["items"] == []
    notice = db.scalar(select(SysNotify).where(SysNotify.msg_type == reminders.NOTICE).limit(1))
    assert not reminders.eligible(db, notice)


def test_owner_reminders_group_current_and_next_forecasts_at_tuesday_friday_ten(db, source_only, monkeypatch):
    wb, _ = source_only
    owner = db.scalar(select(SysUser).where(SysUser.wecom_userid == "xiekai"))
    one = sales_row(3, "两月都有计划", "客户", 100)
    two = sales_row(4, "次月计划", "客户", 60)
    paid = sales_row(5, "已结清款", "客户", 180)
    collective = sales_row(6, "公司统一处理", "客户", 70)
    for item, name, outstanding in ((one, owner.name, 100), (two, owner.name, 60),
                                    (paid, owner.name, 0), (collective, "公司整体", 70)):
        item["cells"][3], item["cells"][9] = name, outstanding
    one["cells"][10], one["cells"][12] = 30, 30
    two["cells"][12] = 20
    paid["cells"][10], collective["cells"][10] = 5, 10
    tab = sales(one, two, paid, collective)
    tab["rows"][0]["cells"][10:13] = ["12月预计可回款金额", "12月回款进度", "27年1月达回款条件，应回款金额"]
    tab["rows"].append({"row": 8, "cells": [None] * 10 + [45, None, 50]})
    wb.sheets = [tab, older()]
    db.commit()
    registry_jobs = registry.JOBS
    from app.jobs import load_all
    load_all()
    cron = registry_jobs["collection_owner_followup_reminders"].cron
    trigger = CronTrigger(timezone=TZ, **cron)
    friday = datetime(2026, 12, 18, 10, tzinfo=TZ)
    assert trigger.get_next_fire_time(None, datetime(2026, 12, 17, 11, tzinfo=TZ)) == friday
    assert trigger.get_next_fire_time(friday, friday) == datetime(2026, 12, 22, 10, tzinfo=TZ)

    monkeypatch.setenv("FAKE_TODAY", "2026-12-18")
    try:
        with collection_menu(db, owner):
            count, ids = reminders.scan_owner_followups(db)
            assert count == 1 and len(ids) == 1
            assert reminders.scan_owner_followups(db) == (0, [])
            notice = db.get(SysNotify, ids[0])
            assert notice.user_id == owner.id and notice.ref_id == "2026-12-18"
            assert "2 项合同" in notice.content and "已结清款" not in notice.content
            assert parse_qs(urlsplit(notice.link).query)["owner"] == [owner.name]
            assert reminders.eligible(db, notice)
            monkeypatch.setenv("FAKE_TODAY", "2026-12-19")
            assert not reminders.eligible(db, notice)
    finally:
        db.execute(delete(SysNotify).where(SysNotify.msg_type == reminders.OWNER_NOTICE))
        db.commit()
