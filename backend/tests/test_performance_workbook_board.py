"""Fixed workbook performance, regional planning and exports use the same measures."""
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook

from tests.conftest import data
from tests.test_business_workbook import sales_row, source_only  # noqa: F401
from tests.test_contract_workbook import older, sales

API = "/api/v1/performance"


@pytest.fixture
def performance_source(db, source_only, monkeypatch):
    wb, _ = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-11-18")
    recent = sales_row(3, "本年合同", "新客户", 100, received=30)
    recent["cells"][3] = "新负责人"
    recent["cells"][7:14] = ["2026-03-05", 30, 70, 60, "11月10日已到账30元", 10, "2026-11-10"]
    current = sales(recent)
    past = older((3, "历史合同", 200, "2025-06-10", 40, 160), (4, "待补充合同", 125, "2024-02-02", None, None))
    past["rows"][2]["cells"][10:13] = [80, "11月11日已到账40元", 5]
    for sheet, values in [(current, [60, 30, 10]), (past, [80, 40, 5])]:
        sheet["rows"][0]["cells"][10:13] = ["11月预计可回款金额", "11月回款进度", "12月预计可回款金额"]
        sheet["rows"].append({"row": 8, "cells": [None] * 10 + values})
    wb.sheets = [current, past]
    db.commit()
    return wb


def test_scope_matches_plans_and_export(client, login, performance_source):
    def get(path, **params):
        return client.get(API + path, params=params, headers=login("admin"))

    all_rows = data(get("/board"))
    assert all_rows["regions"] == ["阳春", "未注明"]
    assert Decimal(all_rows["summary"]["planned_month"]) == 140
    assert all_rows["summary"]["planned_month_count"] == 2
    for region, amount, plan, following in [("阳春", 100, 60, 10), ("未注明", 325, 80, 5)]:
        b = data(get("/board", business_line=region))
        assert b["regions"] == all_rows["regions"]
        assert [r["name"] for r in b["by_line"]] == [region]
        assert Decimal(b["summary"]["contract_amount"]) == amount
        assert Decimal(b["summary"]["planned_month"]) == plan
        assert Decimal(b["summary"]["planned_next"]) == following
        assert b["summary"]["planned_month_count"] == 1
        assert b["summary"]["overdue"] is None and b["aging"]["not_due"] is None
        assert all(r["cost"] is r["gross_profit"] is r["current_node"] is r["milestone_total"] is None
                   for r in b["projects"])
        book = load_workbook(BytesIO(get("/board/export", business_line=region).content))
        assert {r[2] for r in list(book["运营项目"].values)[1:]} == {region}
        assert list(book["区域汇总"].values)[-1][6:8] == (plan, following)
        assert "成本" not in list(book["运营项目"].values)[0] and "回款账龄" not in book
    blank = next(r for r in all_rows["projects"] if r["name"] == "待补充合同")
    assert blank["received"] is blank["receivable"] is blank["status"] is None
    assert blank["status_name"] == "未收未填写"
    assert data(get("/board", business_line="没有该区域"))["summary"]["planned_month_count"] == 0


def test_receipt_period_vs_signing_period(client, login, performance_source):
    def get(path, period):
        return client.get(API + path, params={"period": period}, headers=login("admin"))

    nov = data(get("/overview", "2026-11"))
    assert Decimal(nov["year_sign"]["amount"]) == 100
    assert Decimal(nov["year_pay"]["amount"]) == 70
    assert nov["year_pay"]["months"] == ["2026-11"] and not nov["year_pay"]["complete"]
    for group in ("by_line", "by_owner"):
        assert sum(Decimal(x["month_pay"]) for x in nov[group]) == 70
        assert sum(Decimal(x["year_pay"]) for x in nov[group]) == 70
    earlier = data(get("/overview", "2026-04"))
    assert earlier["month_pay"]["amount"] is earlier["year_pay"]["amount"] is None
    assert earlier["month_pay"]["count"] is earlier["trend"][-1]["pay"] is None
    assert earlier["planned_pay"]["amount"] is None
    assert all(x["month_pay"] is x["year_pay"] is None for x in earlier["by_line"])
    book = load_workbook(BytesIO(get("/export", "2026-04").content))
    assert book["业绩总览"]["B4"].value is book["业绩总览"]["B5"].value is None
    assert book["近12月趋势"]["C13"].value is None
    assert get("/overview", "2026-13").status_code == 400


def test_legacy_board_export_respects_business_line(client, login):
    headers = login("admin")
    lines = data(client.get(API + "/board", headers=headers))["by_line"]
    assert lines
    target = lines[0]
    response = client.get(API + "/board/export", params={"business_line": target["business_line"]}, headers=headers)
    book = load_workbook(BytesIO(response.content))
    assert {row[2] for row in list(book["运营项目"].values)[1:]} == {target["name"]}
    assert "业务线汇总" in book and "回款账龄" in book


def test_unverified_forecast_is_blank_even_when_filtered(db, client, login, performance_source):
    from copy import deepcopy

    tabs = deepcopy(performance_source.sheets)
    tabs[1]["rows"][-1]["cells"][10] = 10000  # Break the other region's original control total.
    performance_source.sheets = tabs
    db.commit()
    headers = login("admin")
    params = {"business_line": "阳春"}
    board = data(client.get(API + "/board", params=params, headers=headers))
    assert board["summary"]["planned_month"] is board["summary"]["planned_month_count"] is None
    assert board["projects"][0]["planned_month"] is board["by_line"][0]["planned_month"] is None
    assert Decimal(board["summary"]["planned_next"]) == 10
    book = load_workbook(BytesIO(client.get(API + "/board/export", params=params, headers=headers).content))
    assert book["区域汇总"]["G3"].value is None and book["区域汇总"]["H3"].value == 10


def test_unavailable_signing_source_keeps_nulls(client, login, performance_source, monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", "2027-02-01")
    headers = login("admin")
    result = data(client.get(API + "/overview", headers=headers))
    assert result["month_sign"]["amount"] is result["year_sign"]["amount"] is None
    assert result["trend"][-1]["sign"] is None
    assert not result["year_sign"]["available"] and "2027" in result["year_sign"]["note"]
