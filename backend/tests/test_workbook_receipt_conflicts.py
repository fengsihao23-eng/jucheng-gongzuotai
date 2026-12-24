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


@pytest.mark.parametrize("payment_note", [
    "12月已回款7920元（集成+软件开发）剩余未回款项是维保款，尚未报账",
    "12月已回款：集成1140元+软件开发6780元；剩余未回款项是维保款，尚未报账",
])
def test_bank_receipts_reconcile_notes_with_mixed_balances_and_repeated_project_names(monkeypatch, payment_note):
    from app.services import contract_workbook_layout as layout

    wb = workbook(receipt("12月10日已回款100元"), total=100)
    history = older(
        (3, "运维项目", 2000, "2024-10-10", 1000, 1000),
        (6, "监测项目", 5000, "2024-10-10", None, None),
        (7, "监测项目", 4000, "2024-10-10", 3000, 1000),
        (8, "校园项目", 10000, "2024-10-10", 8000, 2000),
        (9, "预计回款", 10000, "2024-10-10", None, None),
    )
    history["rows"][0]["cells"][11] = "12月回款进度"
    history["rows"][2]["cells"][11] = "已完成12月回款：123元第一期维保款\n12-17"
    history["rows"][4]["cells"][11] = "已完成12月回款：500元终验款；第五期款预计下月到账\n12-22"
    history["rows"][5]["cells"][11] = payment_note + "\n12-15"
    history["rows"][6]["cells"][11] = "预计回款300元，其余款项尚未到账"
    history["rows"].append({"row": 10, "cells": [None] * 11 + [8543]})
    wb.sheets = [wb.sheets[0], history]
    bank = {
        ("2026-12", layout.norm("运维项目-第一期维保款")): [("2026-12-17", Decimal("123.00"), "银行甲")],
        ("2026-12", layout.norm("监测项目—终验款")): [("2026-12-22", Decimal("500.00"), "银行乙")],
        ("2026-12", "校园项目"): [("2026-12-15", Decimal("7920.00"), "银行丙")],
        ("2026-12", "预计回款"): [("2026-12-15", Decimal(300), "银行丁")],
    }
    monkeypatch.setattr(collection_receipt_review, "inputs", lambda *args: ({}, bank))
    bucket = workbook_metrics.collection_periods(wb, period="2026-12")["2026-12"]
    assert bucket["available"] and not bucket["review_items"]
    assert all(control["matches"] for control in bucket["controls"])
    assert [(r["row"], r["date"], r["amount"]) for r in bucket["rows"] if r["receipt_evidence"] == "bank"] == [
        (3, "2026-12-17", "123.00"), (7, "2026-12-22", "500.00"), (8, "2026-12-15", "7920.00")]
    assert workbook_metrics.amount(bucket["rows"]) == 8643


def test_same_bank_receipt_cannot_confirm_two_workbook_rows(monkeypatch):
    row = receipt("12月10日已回款100元", received=0, paid=None)
    row["cells"][1] = "重复名称"
    wb = workbook(row)
    history = older((3, "重复名称", 1000, "2024-10-10", 0, 1000))
    history["rows"][0]["cells"][11] = "12月回款进度"
    history["rows"][2]["cells"][11] = "12月10日已回款100元"
    history["rows"].append({"row": 8, "cells": [None] * 11 + [100]})
    wb.sheets = [wb.sheets[0], history]
    bank = {("2026-12", "重复名称-尾款"): [("2026-12-10", Decimal(100), "同一条银行流水")]}
    monkeypatch.setattr(collection_receipt_review, "inputs", lambda *args: ({}, bank))
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["available"] and not bucket["rows"]
    assert {(i["sheet_id"], i["kind"]) for i in bucket["review_items"]} == {
        ("sales-sheet", "remark"), ("older", "remark")}


@pytest.mark.parametrize(("progress", "bank_project", "bank_date"), [
    ("12/10 到款", "具体项目-运维款", "2026-12-10"),
    ("12/10 到款100元", "具体项目-其他公司", "2026-12-10"),
    ("12/10 到款100元", "具体项目-运维款", "2026-12-11"),
])
def test_bank_suffix_never_overrides_project_amount_or_date(monkeypatch, progress, bank_project, bank_date):
    row = receipt(progress, received=0, paid=None)
    row["cells"][1] = "具体项目"
    wb = workbook(row, total=120)
    bank = {("2026-12", bank_project): [(bank_date, Decimal(100), "另需核对")]}
    monkeypatch.setattr(collection_receipt_review, "inputs", lambda *args: ({}, bank))
    bucket = workbook_metrics.collection_periods(wb)["2026-12"]
    assert not bucket["available"] and not bucket["rows"]
    assert any(i["kind"] == "remark" for i in bucket["review_items"])


def test_admin_can_delegate_receipt_review_without_granting_financial_corrections(db, client, login, source_only):
    from sqlalchemy import select

    from app.core.permissions import COLLECTION_RECEIPT_REVIEW
    from app.models import SysUser

    wb, _ = source_only
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zhangzhenhua"))
    staff, admin = login("zhangzhenhua"), login("admin")
    own = receipt("12月已回款，待财务补充金额", paid=None, received=0)
    own["cells"][3] = user.name
    other = receipt("12月已回款，待财务补充金额", row=4, paid=None, received=0)
    other["cells"][3] = "另一位负责人"
    wb.sheets = workbook(own, other).sheets
    db.commit()

    path = f"/api/v1/admin/users/{user.id}"
    review = BASE + "/collections/receipt-review"
    month = {"period": "2026-12"}
    state = data(client.get(path + "/effective-permissions", headers=admin))
    catalog = data(client.get("/api/v1/admin/roles", headers=admin))["permission_groups"]
    options = next(g["buttons"] for g in catalog if g["key"] == "collections")
    assert options[COLLECTION_RECEIPT_REVIEW] == "回款核对管理"

    def grant(settings, version, headers=admin):
        return client.put(path + "/permissions", headers=headers, json={
            "role_codes": state["assigned_roles"], "permissions": settings, "expected_revision": version})

    settings = state["individual_permissions"] or state["inherited_permissions"]
    settings = {**settings, "menus": sorted(set(settings["menus"]) | {"collections"}),
                "buttons": [COLLECTION_RECEIPT_REVIEW]}
    assert grant(settings, state["permission_revision"], headers=staff).status_code == 403
    changed = data(grant(settings, state["permission_revision"]))
    try:
        assert COLLECTION_RECEIPT_REVIEW in changed["buttons"]
        assert "receivables:correct" not in changed["buttons"]
        assert changed["all_business_access"] == state["all_business_access"] is False
        queue = data(client.get(review, params=month, headers=staff))
        assert queue["can_manage"] and queue["pending"] == 1 and queue["source_url"] is None
        [my_item] = queue["items"]
        assert my_item["row"] == 3
        admin_queue = data(client.get(review, params=month, headers=admin))
        assert admin_queue["pending"] == 3

        def save(item, action="exclude"):
            return client.post(f"{review}/{item['key']}", params=month, headers=staff, json={
                "revision": queue["revision"], "expected_review_id": item["version"],
                "action": action, "reason": "测试核对结论"})

        for item in admin_queue["items"]:
            if item["row"] != 3:
                assert save(item, "detail" if item["kind"] == "control" else "exclude").status_code == 409
        reminders = data(client.get("/api/v1/organizer", params={"module": "collections"}, headers=staff))
        [reminder] = [item for item in reminders["items"] if item["kind"] == "回款核对"]
        assert reminder["title"] == "2026-12 · 1 项回款待核对"
        assert data(save(my_item))["pending"] == 0
    finally:
        current = data(client.get(path + "/effective-permissions", headers=admin))
        data(grant(state["individual_permissions"], current["permission_revision"]))
    assert save(my_item).status_code == 403
