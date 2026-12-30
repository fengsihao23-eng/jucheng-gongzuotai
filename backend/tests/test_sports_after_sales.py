from copy import deepcopy
from datetime import date, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.response import BizError
from app.core.timeutil import utcnow
from app.jobs import load_all, registry
from app.models import OpsMember, OpsMemberView, OpsProject, OpsProjectFeatures, SysDict, SysUser
from app.services import sports_after_sales as service
from tests.conftest import data
from tests.test_business_workbook import source_only  # noqa: F401

BASE = "/api/v1/operations"
FEED = BASE + "/sports-after-sales/feed"


def tables(n=2):
    # 日期序号、问题列和月份均打乱，包含实际零值及全角符号。
    battery = "电池问题（充不进电）"
    return {
        "按年汇总": [["序号", "问题类别", "全年条数（每日求和）", "占比"],
                 [1, battery, 12 * n, "100%"], [2, "显示问题", 0, 0], ["", "全年总计", 12 * n, 1]],
        "按月汇总": [["月份", "显示问题", "电池问题(充不进电)", "月度合计"],
                 *[[(date(2026, m, 1) - date(1899, 12, 30)).days, 0, 2 * n if m == 9 else 0 if m == 1 else n,
                    2 * n if m == 9 else 0 if m == 1 else n] for m in range(12, 0, -1)],
                 ["全年总计", 0, 12 * n, 12 * n]],
    }


def sheets(raw):
    return [{"name": title, "rows": [{"row": i, "cells": row} for i, row in enumerate(rows, 1)]}
            for title, rows in raw.items()]


def test_parse_annual_and_monthly():
    values = tables()
    values["按月汇总"][1][0] = "12月"
    values["按年汇总"][1][2] = {"value": 24, "formula": "=SUM(C1:C2)"}
    report = service.parse(service._tables(sheets(values)))
    assert report["monthly"] == [0, 2, 2, 2, 2, 2, 2, 2, 4, 2, 2, 2]
    assert report["categories"][0]["label"] == "电池问题（充不进电）"
    assert report["categories"][0]["values"] == report["monthly"]
    assert report["categories"][1]["values"] == [0] * 12
    assert report["total"] == 24 and report["year"] == 2026


@pytest.mark.parametrize("sheet,row,column,value", [
    ("按年汇总", 1, 2, 25), ("按年汇总", 1, 3, .8), ("按年汇总", 2, 0, 1),
    ("按月汇总", 0, 1, "未核对"), ("按月汇总", 1, 0, "1月"), ("按月汇总", 1, 0, "2025-12"),
    ("按月汇总", 1, 1, None), ("按月汇总", 1, 2, -1), ("按月汇总", 1, 2, 2.1),
    ("按月汇总", 1, 3, 0), ("按月汇总", -1, 1, 1), ("按月汇总", -1, 3, 0),
])
def test_no_partial_publish(sheet, row, column, value):
    raw = tables()
    raw[sheet][row][column] = value
    with pytest.raises(BizError):
        service.parse(raw)


@pytest.fixture
def sports(db, source_only, monkeypatch):
    wb, actor = source_only
    wb.config = {**wb.config, "binding_id": "pinned-reader"}
    project = OpsProject(name="体育综合", owner_id=actor.id)
    db.add(project)
    db.flush()
    db.add(OpsProjectFeatures(project_id=project.id, sections=["after_sales"], updated_by=actor.id))
    db.commit()
    monkeypatch.setattr(settings, "sports_after_sales_project_id", project.id)
    monkeypatch.setattr(settings, "sports_after_sales_docid", "e3_sports_test")
    monkeypatch.setattr(settings, "sports_after_sales_feed_key", SecretStr("test" * 10))
    monkeypatch.setattr(settings, "sports_after_sales_replica", False)
    yield project, actor
    db.rollback()
    db.execute(delete(SysDict).where(SysDict.dict_type == service.JOB, SysDict.dict_key == str(project.id)))
    db.execute(delete(OpsMemberView).where(OpsMemberView.project_id == project.id))
    db.execute(delete(OpsMember).where(OpsMember.project_id == project.id))
    db.delete(project)
    db.commit()


def test_sync_version_failure_recovery_and_scope(client, login, db, sports, monkeypatch):
    project, actor = sports
    path = f"{BASE}/{project.id}/after-sales"
    admin, member = login("admin"), login("xiekai")
    options = data(client.get(BASE + "/options", params={"project_id": project.id}, headers=admin))
    assert "after_sales" in [item["value"] for item in options["features"]]
    assert data(client.get(path, headers=admin))["report"] is None
    assert client.get(path, headers=member).status_code == 404
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "xiekai"))
    db.add(OpsMember(project_id=project.id, user_id=uid, role="viewer"))
    db.commit()
    assert not data(client.get(path, headers=member))["source"]["can_sync"]
    assert client.post(path + "/sync", headers=member).status_code == 403
    prior = []
    raw = tables()
    def fetch(config, previous, **kwargs):
        assert config["docid"] == "e3_sports_test" and config["binding_id"] == "pinned-reader"
        prior.append(previous)
        if len(prior) == 2:
            return "2", None
        return str(len(prior) + 1), sheets(deepcopy(raw))

    monkeypatch.setattr(service, "fetch_workbook", fetch)
    assert data(client.post(path + "/sync", headers=admin))["changed"]
    original = data(client.get(path, headers=member))
    assert original["report"]["total"] == 24 and not original["source"]["stale"]
    assert not service.sync(db)["changed"]
    raw["按月汇总"].pop(2)
    assert service.sync(db)["status"] == "failed"
    retained = data(client.get(path, headers=admin))
    assert retained["report"] == original["report"] and retained["source"]["stale"]
    assert retained["source"]["synced_at"] == original["source"]["synced_at"]
    raw = tables(5)
    assert service.sync(db)["changed"] and prior == [None, "2", "2", "2"]
    assert data(client.get(path, headers=admin))["report"]["total"] == 60

    db.add(OpsMemberView(project_id=project.id, user_id=uid, sections=["tasks"], updated_by=actor.id))
    other = OpsProject(name="体育综合", owner_id=actor.id)
    db.add(other)
    db.flush()
    db.add(OpsProjectFeatures(project_id=other.id, sections=["after_sales"], updated_by=actor.id))
    db.commit()
    assert client.get(path, headers=member).status_code == 403
    assert client.get(f"{BASE}/{other.id}/after-sales", headers=admin).status_code == 404
    db.delete(other)
    db.get(OpsProjectFeatures, project.id).sections = ["tasks"]
    db.commit()
    assert client.get(path, headers=admin).status_code == 403
    assert service.sync(db)["status"] == "skipped"


def test_read_only_replication_rechecks_source(db, client, sports, monkeypatch):
    project, actor = sports
    monkeypatch.setattr(service, "fetch_workbook", lambda *a, **kw: ("5", sheets(tables())))
    assert service.sync(db)["changed"]
    assert client.get(FEED).status_code == 403
    assert client.get(FEED, headers={"X-Sports-Feed-Key": "incorrect"}).status_code == 403
    headers = {"X-Sports-Feed-Key": "test" * 10}
    result = client.get(FEED, headers=headers)
    payload = data(result)
    assert result.headers["cache-control"] == "no-store"
    assert set(payload) == {"docid", "revision", "source_checked_at", "synced_at", "tables"}
    monkeypatch.setattr(settings, "sports_after_sales_replica", True)
    assert client.get(FEED, headers=headers).status_code == 403
    def get(url, **kwargs):
        assert url == service.FEED_URL and kwargs["headers"] == headers and not kwargs["follow_redirects"]
        return service.httpx.Response(200, json={"data": payload}, request=service.httpx.Request("GET", url))
    monkeypatch.setattr(service.httpx, "get", get)
    payload.update(revision="6", tables=tables(3))
    assert service.sync(db)["changed"]
    for invalid in ({"revision": "4"}, {"docid": "other"},
                    {"source_checked_at": (utcnow() - timedelta(hours=3)).isoformat()}, {"tables": {}}):
        old = payload
        payload = {**old, **invalid}
        assert service.sync(db)["status"] == "failed"
        assert service.view(db, actor, project)["report"]["total"] == 36
        payload = old
    assert not service.sync(db)["changed"]
    assert not service.view(db, actor, project)["source"]["stale"]


def test_sync_scheduler():
    load_all()
    job = registry.JOBS[service.JOB]
    assert job.automatic_sync and job.cron == {"hour": "*/2", "minute": 27}
