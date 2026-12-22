"""Annual signing tabs, missing sources, period cutoffs and year-specific sync snapshots."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import CsXftConsult
from app.services import (board_service, business_workbook as source, contract_workbook_sync,
                          cs_xft_source, workbook_board, workbook_metrics)
from tests.conftest import data
from tests.test_business_workbook import sales_row, source_only
from tests.test_contract_workbook import changing_source, older, sales
from tests.test_cs_workbench import fake_xft_sync, make_xft_sheet

BASE = "/api/v1/business-workbook/contracts"


def annual(year, title=None):
    row = sales_row(3, f"{year}年合同", "合成客户", 125)
    row["cells"][7] = f"{year}-01-01"
    outside = sales_row(4, "误填其他年份", "合成客户", 900)
    return {**sales(row, outside), "id": f"tab-{year}", "name": title or f"{year}年销售合同"}


def test_rollover_pinned_source_and_drills(db, source_only, client, login, monkeypatch):
    wb, p = source_only
    wb.config = {**wb.config, "profiles": {"sales-sheet": "sales", "older": "older"}}
    db.commit()
    monkeypatch.setenv("FAKE_TODAY", "2027-01-02")
    tabs = [*wb.sheets, older((3, "旧合同", 90, "2025-11-01", 0, 90)),
            annual(2027, "8、2027年销售合同"), annual(2028), annual(2029, "备份、2027年销售合同")]
    changing_source(monkeypatch, tabs)
    contract_workbook_sync.sync(db, wb.source_key, force=True)
    headers = login("admin")
    current = data(client.get(BASE, headers=headers))
    assert current["period"]["year"] == "2027" and current["years"] == ["2028", "2027", "2026", "2025"]
    assert current["total"] == 1 and current["items"][0]["sheet_id"] == "tab-2027"
    assert current["period"]["source_names"] == ["8、2027年销售合同"]
    assert source.page(db, p, "contracts", sign_month="2028-01")["items"][0]["sheet_id"] == "tab-2028"
    assert source.page(db, p, "contracts", year="2026")["total"] == 1
    assert source.page(db, p, "contracts", year="2025")["total"] == 1
    assert [s.id for s in source.collection_sheets(wb)] == ["sales-sheet", "older"]
    overview = workbook_board.signing(wb, date(2027, 1, 2))
    assert overview["year"]["amount"] == Decimal("125")
    rows = data(client.get(BASE, headers=headers, params=overview["year"]["drill"]["query"]))
    assert rows["items"] == current["items"]
    report = data(client.post(BASE + "/report-query", headers=headers, json={"question": "按区域统计合同金额"}))
    assert Decimal(report["summary"]["amount"]) == 125
    span = source.page(db, p, "contracts", start="2026-01-01", end="2027-01-01")
    assert span["summary"]["groups"] == span["total"] == 2
    assert Decimal(span["summary"]["amount"]["value"]) == 225


def test_missing_and_duplicate_tabs_do_not_imply_zero_or_double_count(db, source_only, monkeypatch):
    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2027-01-03")
    for extra in ([], [annual(2027), {**annual(2027, "2、2027年销售合同"), "id": "duplicate"}]):
        wb.sheets = [wb.sheets[0], *extra]
        result = source.page(db, p, "contracts")
        assert result["total"] == 0 and not result["available"] and "2027年销售合同" in result["note"]
        assert not result["sheet"] and result["summary"]["amount"]["value"] is None
        assert result["quick_stats"]["month"]["amount"] is None
        history = workbook_board.monthly(wb, 2027)
        assert history["totals"]["sign_amount"] is None and not history["sign_available"]
        signing = workbook_board.signing(wb, date(2027, 1, 3))
        assert signing["year"]["amount"] is None and signing["year"]["yoy"] is None
        assert workbook_metrics.contract_metrics(wb, date(2026, 1, 1), date(2026, 12, 31))["amount"] == 100


def test_future_comparison_uses_planned_bounds_without_actuals(db, source_only, monkeypatch, client, login):
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")
    snapshot = client.get("/api/v1/board/overview?period=2027-01", headers=login("admin"))
    assert snapshot.status_code == 400 and "尚未开始" in snapshot.json()["message"]
    for metric, period in (("sign", "2027-01"), ("payment", "2027-W01")):
        result = board_service.compare(db, metric, period, "2026-12")
        assert result["a"]["start"] <= result["a"]["end"]
        assert result["b"]["end"] == date(2026, 12, 22)
        assert result["a"]["value"] is None and result["diff"] is None and "尚未开始" in result["conclusion"]


def test_current_month_stops_at_today_for_receipts_and_signing(source_only, monkeypatch):
    wb, _ = source_only
    row = sales_row(3, "未来到账", "合成客户", 100, received=100)
    row["cells"][7:15] = ["2026-12-28", 100, 0, None, "12月28日已回款100元", None, "2026-12-28", None]
    tab = sales(row)
    tab["rows"][0]["cells"][11] = "12月回款进度"
    tab["rows"].append({"row": 7, "cells": [None] * 11 + [100]})
    wb.sheets = [tab, older()]
    for when, expected in (("2026-12-22", 0), ("2026-12-28", 100), ("2027-01-01", 100)):
        monkeypatch.setenv("FAKE_TODAY", when)
        month = workbook_board.monthly(wb, 2026)["months"][-1]
        assert month["sign_amount"] == month["pay_amount"] == expected


def test_xft_unchanged_revision_reselects_year(db, fake_xft_sync, monkeypatch):
    # Contain refresh()'s commits so the original fixture survives this test.
    with Session(bind=db.connection(), join_transaction_mode="create_savepoint", expire_on_commit=False) as session:
        cs_xft_source.configure(session, {"url": "https://doc.weixin.qq.com/sheet/example_xft_annual"})
        fake_xft_sync["sheets"] = [
            make_xft_sheet([["咨询", "", "", "", f"新年{year}", "", "", "", f"{year}-01-01"]], name=f"{year}年")
            for year in (2026, 2027)]
        for day, expected in (("2026-12-31", True), ("2027-01-01", True), ("2027-01-02", False)):
            monkeypatch.setenv("FAKE_TODAY", day)
            result = cs_xft_source.refresh(session)
            assert result["changed"] is expected and result["year"] == int(day[:4])
        assert set(session.scalars(select(CsXftConsult.description).where(CsXftConsult.year.in_([2026, 2027])))) == {
            "新年2026", "新年2027"}
