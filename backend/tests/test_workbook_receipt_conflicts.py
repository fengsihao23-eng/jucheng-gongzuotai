"""Reconciliation must preserve dated cash and never add incompatible evidence twice."""
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest

from app.models import ContractWorkbook
from app.services import collection_receipt_review, report_service, workbook_board, workbook_metrics
from tests.conftest import data
from tests.test_business_workbook import BASE, sales_row, source_only  # noqa: F401
from tests.test_contract_workbook import older, sales


@pytest.fixture(autouse=True)
def reporting_day(monkeypatch):
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")


def receipt(progress, *, row=3, signed="2026-12-10", paid="2026-12-10", received=100, note=None):
    entry = sales_row(row, f"测试合同{row}", "合成客户", 100)
    entry["cells"][7:15] = [signed, received, 100 - received, None, progress, None, paid, note]
    return entry


def workbook(*rows, total=100):
    tab = sales(*rows)
    tab["rows"][0]["cells"][11] = "12月回款进度"
    tab["rows"].append({"row": 12, "cells": [None] * 11 + [total]})
    return ContractWorkbook(id=1, config={}, source_key="test-receipts", sheets=[tab, older()])


@pytest.mark.parametrize("signed", ["2026-12-10", "2026-01-01"])
def test_discrepant_settlement_dates_are_not_two_receipts(signed):
    wb = workbook(receipt("12月11日已回款100元", signed=signed))
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["available"] and not bucket["rows"]
    [item] = bucket["review_items"]
    assert item["kind"] == "remark" and "2026-12-10" in item["reason"]
    assert item["actions"] == ["confirm", "exclude"] and not item["verified"]
    assert workbook_metrics.collection_metrics(wb, "2026-12", include_partial=True)["status"] == "review"


@pytest.mark.parametrize("signed", ["2026-12-10", "2026-01-01"])
def test_numeric_progress_uses_unique_payment_day_for_board_and_weekly_report(db, source_only, signed):
    wb, _ = source_only
    wb.sheets = workbook(receipt(100, signed=signed)).sheets
    db.commit()
    assert workbook_board.payment(db, wb, date(2026, 12, 9))["amount"] == 0
    assert workbook_board.payment(db, wb, date(2026, 12, 10))["today"] == {"amount": 100, "count": 1}
    [payment] = report_service.payments_between(db, date(2026, 12, 7), date(2026, 12, 13))
    assert payment["payment_date"] == date(2026, 12, 10) and payment["amount"] == 100


def test_month_total_preserves_distinct_equal_instalments_without_guessing_a_date():
    note = "2026年12月3日已回款50元；2026年12月10日已回款50元"
    wb = workbook(receipt(100, signed="2026-01-01", note=note))
    metric = workbook_metrics.collection_metrics(wb, "2026-12")
    assert metric["amount"] == 100
    assert [(r["date"], r["amount"]) for r in metric["rows"]] == [
        ("2026-12-03", "50.00"), ("2026-12-10", "50.00")]
    undated = workbook(receipt(50, signed="2026-01-01", paid=None), total=50)
    [row] = workbook_metrics.collection_metrics(undated, "2026-12")["rows"]
    assert row["date"] is None


def test_adding_a_payment_date_and_changing_a_subtotal_cannot_restore_removed_cash():
    wb = workbook(receipt(100, paid=None))
    [original] = workbook_metrics.collection_metrics(wb, "2026-12")["rows"]
    assert original["date"] is None and original["deletion_key"]
    wb._removed_receipt_keys = {original["deletion_key"]}
    wb.sheets = workbook(receipt(100), total=90).sheets
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["rows"] and not bucket["available"]
    assert not any(item.get("automatic") for item in bucket["review_items"])


@pytest.mark.parametrize("progress", [-10, "12月10日已退回10元"])
def test_standalone_reversal_needs_review_even_without_a_positive_receipt(progress):
    wb = workbook(receipt(progress, received=0, paid=None), total=0)
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["available"] and not bucket["rows"]
    [remark] = bucket["review_items"]
    assert remark["kind"] == "remark" and "退款" in remark["reason"]


@pytest.mark.parametrize("progress", [0, "0元", "12月10日已回款0元", "本月已回款0元", "12/10 已入账0元"])
def test_zero_never_creates_a_receipt_or_matches_unrelated_bank_cash(monkeypatch, progress):
    wb = workbook(receipt(progress, received=0, paid=None), total=0)
    bank = {("2026-12", "测试合同3"): [("2026-12-10", Decimal(30), "测试银行")]}
    monkeypatch.setattr(collection_receipt_review, "inputs", lambda *args: ({}, bank))
    metric = workbook_metrics.collection_metrics(wb, "2026-12")
    assert metric["available"] and metric["count"] == metric["amount"] == 0


@pytest.mark.parametrize(("progress", "note"), [
    ("12月10日到账100元，已退回10元", None),
    ("12月10日到账100元", "银行冲正10元"),
    ("12月10日到账100元，已退款10元", None),
])
def test_dispute_blocks_automatic_subtotal_but_preserves_other_bank_receipts(monkeypatch, progress, note):
    wb = workbook(receipt(progress, note=note),
                  receipt("12月11日到账30元", row=4, received=30, paid=None), total=120)
    bank = {("2026-12", "测试合同3"): [("2026-12-10", Decimal("100.00"), "银行甲")],
            ("2026-12", "测试合同4"): [("2026-12-11", Decimal("30.00"), "银行乙")]}
    monkeypatch.setattr(collection_receipt_review, "inputs", lambda *args: ({}, bank))
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["available"]
    assert not any(item.get("automatic") for item in bucket["review_items"])
    [remark] = [item for item in bucket["review_items"] if item["kind"] == "remark"]
    assert "退款" in remark["reason"] and not remark["suggested"] and not remark["verified"]
    [kept] = bucket["rows"]
    assert kept["amount"] == "30.00" and kept["receipt_evidence"] == "bank"


def test_manual_net_receipt_replaces_disputed_cash_and_expires_when_evidence_changes(db, client, login, source_only):
    wb, _ = source_only
    wb.sheets = workbook(receipt("12月10日到账100元", note="已退款10元"), total=90).sheets
    db.commit()
    url, headers = BASE + "/collections/receipt-review", login("admin")
    month = {"period": "2026-12"}
    pending = data(client.get(url, headers=headers, params=month))
    [item] = [item for item in pending["items"] if item["kind"] == "remark"]
    resolved = data(client.post(f"{url}/{item['key']}", headers=headers, params=month, json={
        "revision": wb.revision, "action": "confirm", "reason": "核对退款后实际净收",
        "payments": [{"date": "2026-12-10", "amount": "90.00"}],
    }))
    assert resolved["pending"] == 0 and resolved["handled"] == 1
    paid = workbook_metrics.collection_metrics(wb, "2026-12")
    assert paid["amount"] == 90 and paid["count"] == 1 and paid["rows"][0]["receipt_evidence"] == "manual"
    changed = deepcopy(wb.sheets)
    changed[0]["rows"][2]["cells"][14] = "已退款20元"
    wb.sheets = changed
    db.commit()
    assert workbook_metrics.collection_metrics(wb, "2026-12", include_partial=True)["status"] == "review"
