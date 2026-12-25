from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

from openpyxl.utils.cell import get_column_letter, range_boundaries
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import bad_request
from app.jobs import load_all, registry
from app.models import OpsDailyReceipt, OpsProject, SysDict, SysUser
from app.services import operations_daily_income as income, operations_daily_receipts as intake
from tests.conftest import data


def tab(kind, contents, merges=None):
    name = "2026中信" if kind == "qr" else "2026"
    labels = (["序号", "收款日期", "交易金额", "手续费", "实收金额", "备注", "项目"] if kind == "qr"
              else ["序号", "收款日期", "收款银行", "汇款公司", "收入金额", "摘要", "项目"])
    return {"id": kind + "-2026", "name": name, "merges": merges or [], "rows": [
        {"row": number, "cells": row} for number, row in enumerate([[name], labels, *contents], 1)
    ]}


def test_original_formats_keep_net_money_dates_and_project_boundaries():
    projects = [(1, "智慧校园"), (2, "体育综合"), (3, "阳光饭堂"), (4, "学科运营"), (5, "OA无纸化办公")]
    bank = tab("bank", [
        [1, 46312.5, "中行", "客户", "110.20", "智慧校园服务"],
        [2, "2026/10/17", "中行", "客户", 200, "日常体测"],
        [3, "2026/10/17", "中行", "结算账户", 2100, "智慧校园+体育跳绳，晖腾账户提现"],
        [4, "2026/10/17", "中行", "客户", 1200, "智慧校园与体育跳绳"],
        [5, "2026/10/17", "中行", "客户", 100, "项目服务", "阳光智慧饭堂"],
        [6, "2026/10/17", "中行", "客户", 180, "学科项目"],
        [7, "2026/10/17", "中行", "客户", 200, "无纸化办公"],
        [8, "2026/10/17", "中行", "客户", 300, "学校设备采购"],
        [None, None, None, None, 4390.2, "合计"],
        [9],
    ])
    qr = tab("qr", [
        [1, "2026-10-17", 100, .5, {"value": 99.50000000000001, "formula": "C3-D3"}, "跳绳"],
        [2, None, 200, 1, 199, "智慧校园"],
        [3, "2026-10-17", -50, 0, -50, "智慧校园退款"],
        [4, "2026-10-17", 100, 0, 100, "智慧校园转错金额已退回"],
        [5, "2026-10-17", 99, 0, "98.555", "智慧校园"],
        [6, "2026-10-17", 50, 0, 50, "体育跳绳退款"],
    ], ["B3:B4"])
    bank_rows, bank_counts, _ = intake.report_rows("bank", [bank], projects)
    qr_rows, qr_counts, _ = intake.report_rows("qr", [qr], projects)
    assert dict(bank_counts) == {"rows": 8, "unassigned": 2, "excluded": 1, "summary": 1}
    assert dict(qr_counts) == {"rows": 6, "excluded": 1, "invalid": 1, "unassigned": 1}
    assert [row.project_id for row in bank_rows] == [1, 2, None, 3, 4, 5, None]
    assert [(row.project_id, row.received_on, row.amount) for row in qr_rows] == [
        (2, date(2026, 10, 17), Decimal("99.50")), (1, date(2026, 10, 17), Decimal("199.00")),
        (1, date(2026, 10, 17), Decimal("-50.00")), (None, date(2026, 10, 17), Decimal("50.00"))]


def test_bank_source_uses_english_c_end_and_unambiguous_sports_scope():
    projects = [(1, "英语听说"), (2, "体育综合"), (3, "智慧校园"), (4, "一键报警")]
    labels = [
        ("", "英语听说 Ｃ 端收费"),
        ("英语听说C端收费", ""),
        ("", "英语听说考试设备采购"),
        ("", "英语听说C端收费+英语听说B端款"),
        ("", "非英语听说C端收费"),
        ("", "体育"),
        ("", "某校体育模拟测"),
        ("", "某校体育设备采购"),
        ("", "体育综合代收+智慧校园充值"),
        ("", "一键报警三期-体育运动学校安装费"),
    ]
    rows, stats, issues = intake.report_rows("bank", [tab("bank", [
        [i, "2026-10-17", "中行", "客户", i * 10, memo, project]
        for i, (memo, project) in enumerate(labels, 1)
    ])], projects)
    assert [r.project_id for r in rows] == [1, 1, None, None, None, 2, 2, 2, None, 4]
    assert stats["excluded"] == 3 and stats["unassigned"] == 1
    assert len(issues) == 1 and issues[0]["row"] == rows[8].row


def test_scheduled_sync_is_append_only_and_project_details_are_scoped(db, client, login, monkeypatch):
    actor = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    campus = OpsProject(name="智慧校园", owner_id=actor.id)
    sports = OpsProject(name="体育综合", owner_id=actor.id)
    english = OpsProject(name="西柚订单对账验收", owner_id=actor.id)
    db.add_all((campus, sports, english))
    db.commit()
    monkeypatch.setattr(income.xiyou, "PROJECT", english.name)
    monkeypatch.setattr(settings, "wecom_sync_reader_userid", actor.wecom_userid)
    monkeypatch.setattr(type(settings), "source_mode", lambda self, name: "live")
    monkeypatch.setattr(settings, "scheduler_sync_only", True)
    fixtures = {
        "bank": tab("bank", [[1, "2026-10-16", "中行", "客户", 500, "智慧校园"],
                             [2, "2026-10-17", "中行", "客户", 99.5, "体育跳绳"],
                             [3, "2026-10-17", "中行", "客户", 75, english.name]]),
        "qr": tab("qr", [[1, "2026-10-17", 100, .5, 99.5, "体育跳绳"],
                         [2, "2026-10-18", 20, 0, 20, "智慧校园"],
                         [3, "2026-10-17", 75, 0, 75, english.name]]),
    }
    versions = {"bank": 100, "qr": 200}
    calls = []
    failure = False

    @contextmanager
    def bound(principal, binding):
        assert principal.id == actor.id and binding == "test-bound-reader"

        def fetch(method, params):
            calls.append(method)
            kind = params["docid"]
            sheet = fixtures[kind]
            if method == "sheet.version.get":
                return {"version": versions[kind]}
            if failure:
                raise bad_request("测试企微权限失效")
            width = len(sheet["rows"][1]["cells"])
            if method == "sheet.workbook.get":
                return {"sheets": [{"sheet_id": sheet["id"], "name": sheet["name"],
                                     "range": f"A1:{get_column_letter(width)}{len(sheet['rows'])}"}]}
            if method == "sheet.merge.get":
                return {"merges": sheet["merges"]}
            assert method == "sheet.cells.get"
            _, top, _, bottom = range_boundaries(params["range"])
            return {"actual_range": params["range"], "cells": [
                row["cells"] + [None] * (width - len(row["cells"])) for row in sheet["rows"][top - 1:bottom]]}
        yield {}, fetch

    monkeypatch.setattr(income.reader, "_request", bound)
    income.dict_service.put(db, income.JOB, income.CONFIG, {"reader_id": actor.id, "binding_id": "test-bound-reader",
                            "documents": {"bank": "bank", "qr": "qr"}, "enabled": True})
    db.commit()
    try:
        load_all()
        assert registry.JOBS[income.JOB].automatic_sync
        assert income.scheduled(db)["rows"] == 4
        initial = list(db.scalars(select(OpsDailyReceipt).order_by(OpsDailyReceipt.id)))
        assert [r.amount for r in initial] == [Decimal("500"), Decimal("75"), Decimal("99.50"), Decimal("20")]
        assert [(r.source, r.amount) for r in initial if r.project_id == english.id] == [("bank", Decimal("75"))]
        calls.clear()
        assert income.scheduled(db)["rows"] == 0
        assert calls == ["sheet.version.get", "sheet.version.get"]

        fixtures["bank"]["rows"][2]["cells"][4] = 501
        fixtures["bank"]["rows"].append({"row": 6, "cells": [4, "2026-10-19", "中行", "新客户", 10, "智慧校园"]})
        versions["bank"] += 1
        assert income.scheduled(db)["rows"] == 1
        assert len([c for c in calls if c == "sheet.workbook.get"]) == 1
        assert income.config(db)["summary"]["sources"]["qr"]["rows"] == 3
        versions["qr"] += 1
        failure = True
        assert income.scheduled(db)["status"] == "failed"
        assert income.config(db)["versions"] == {"bank": "101", "qr": "200"}
        assert len(db.scalars(select(OpsDailyReceipt)).all()) == 5

        base = f"/api/v1/operations/{campus.id}/income/daily-receipts"
        admin = login("admin")
        assert client.get(base).status_code == 401
        assert client.get(f"/api/v1/operations/{sports.id}/income/daily-receipts",
                          headers=login("zhangzhenhua")).status_code in (403, 404)
        result = data(client.get(base + "?month=2026-10&day=2026-10-16", headers=admin))
        assert result["totals"] == {"bank": "510.00", "qr": "20.00", "total": "530.00"}
        assert result["months"] == ["2026-10"]
        assert result["details"]["items"][0]["id"] == initial[0].id
        assert result["details"]["items"][0]["amount"] == "500.00"
        assert result["source"]["error"] and result["source"]["poll_minutes"] == 120
        assert all(row["date"] != "2026-10-17" for row in result["days"])
        assert any(item["message"].startswith("已归属明细") for item in result["source"]["review"]["items"])
        assert all(campus.id in item["project_ids"] and item["month"] == "2026-10"
                   for item in result["source"]["review"]["items"])
        assert not result["source"]["retry_at"]
        assert client.get(base + "?month=2026-10&day=2026-09-01", headers=admin).status_code == 400
        sports_view = income.view(db, build_principal(actor), sports, "2026-10", date(2026, 10, 17), 1, 20)
        assert sports_view["totals"]["total"] == "99.50"
        assert sports_view["details"]["items"][0]["source"] == "qr"
        assert all(sports.id in item["project_ids"] for item in sports_view["source"]["review"]["items"])
        assert sports_view["source"]["review"]["source_count"] > sports_view["source"]["review"]["count"]
    finally:
        db.execute(delete(OpsDailyReceipt))
        db.execute(delete(SysDict).where(SysDict.dict_type == income.JOB))
        db.delete(campus)
        db.delete(sports)
        db.delete(english)
        db.commit()


def test_label_correction_is_not_a_second_receipt_or_a_blocker_for_backfill():
    from types import SimpleNamespace

    projects = [(1, "智慧校园"), (2, "体育综合")]
    old = [1, "2026-01-13", "银行甲", "客户甲", 10800, "", "体测服务"]
    new = [2, "2026-01-02", "银行甲", "客户乙", 4400, "", "体育综合-测试服务协议"]
    [original], _, _ = intake.report_rows("bank", [tab("bank", [old])], projects)
    posted = SimpleNamespace(**vars(original), id=99, source_row=3, project_label=original.project)
    renamed = [*old[:-1], "体育综合-中学体测服务"]
    parsed, _, _ = intake.report_rows("bank", [tab("bank", [new, renamed])], projects)
    labels = {}
    additions, issues = intake.reconcile(parsed, [posted], label_updates=labels)
    assert not issues and len(additions) == 1 and additions[0].amount == Decimal("4400")
    assert labels["99"]["row"] == 4 and labels["99"]["project_label"] == renamed[-1]
    added = SimpleNamespace(**vars(additions[0]), id=100, source_row=3, project_label=new[-1])
    assert intake.reconcile(parsed, [posted, added]) == ([], [])
    renamed[3] = "其他付款人"
    changed, _, _ = intake.report_rows("bank", [tab("bank", [new, renamed])], projects)
    additions, issues = intake.reconcile(changed, [posted, added])
    assert not additions and len(issues) == 2
    assert all(issue["project_ids"] == [2] and issue["month"] == "2026-01" for issue in issues)


def test_connection_retry_is_bounded_and_clears_on_verified_success(db, monkeypatch):
    actor = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    monkeypatch.setattr(type(settings), "source_mode", lambda *_: "live")
    monkeypatch.setattr(settings, "scheduler_enabled", True)
    clock = income.utcnow()
    monkeypatch.setattr(income, "utcnow", lambda: clock)
    configured = {"reader_id": actor.id, "binding_id": "trusted", "enabled": True, "versions": {"bank": "1", "qr": "2"},
                  "synced_at": clock.isoformat(), "documents": {}, "summary": {}}
    income.dict_service.put(db, income.JOB, income.CONFIG, configured)
    db.commit()
    calls = []
    monkeypatch.setattr(income.cli, "recover_sync_reader", lambda uid, binding: calls.append((uid, binding)))
    fail = True

    def read(db, source):
        if fail:
            raise income.cli.connection_error("unavailable")
        return source["versions"], None, None

    monkeypatch.setattr(income, "preview", read)
    try:
        assert income.scheduled(db)["status"] == "failed"
        state = income.config(db)
        assert state["synced_at"] == configured["synced_at"]
        assert income.scheduled(db, retry=True)["status"] == "skipped"
        project = OpsProject(name="智慧校园", owner_id=actor.id)
        status = income.source_status(db, build_principal(actor), project, "qr", "2026-10", state)
        assert not status["error"] and status["retry_at"]
        clock += timedelta(minutes=6)
        fail = False
        assert income.scheduled(db, retry=True)["rows"] == 0
        assert calls == [(actor.id, "trusted")]
        assert not income.config(db)["last_error"] and not income.config(db)["retry_at"]
        fail = True
        income.scheduled(db)
        for delay in income.RETRY_MINUTES:
            clock += timedelta(minutes=delay)
            assert income.scheduled(db, retry=True)["status"] == "failed"
        assert income.scheduled(db, retry=True)["status"] == "skipped"
        assert income.source_status(db, build_principal(actor), project, "qr", "2026-10", income.config(db))["error"]
    finally:
        db.execute(delete(SysDict).where(SysDict.dict_type == income.JOB))
        db.commit()
