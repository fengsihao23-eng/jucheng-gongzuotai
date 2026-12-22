"""Source exclusivity, financial precision, row lifecycle, and safe failures."""
import copy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from openpyxl import load_workbook
from openpyxl.utils.datetime import to_excel
from sqlalchemy import delete, func, select

from app.core.deps import build_principal
from app.core.response import BizError
from app.core.timeutil import today
from app.models import BizContract, BizOpportunity, BizPayment, ContractWorkbook, SysDict, SysUser
from app.services import business_workbook as svc, contract_workbook_sync as sync, dict_service
from tests.conftest import data
from tests.test_contract_workbook import older, sales, sales_row as workbook_row, tender, changing_source

KEY = "only-workbook-test"
BASE = "/api/v1/business-workbook"


def sales_row(*args, **kwargs):
    row = workbook_row(*args, **kwargs)
    row["cells"][7] = "2026-03-05"
    return row


@pytest.fixture
def source_only(db):
    admin = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    wb = ContractWorkbook(source_key=KEY, config={"title": "指定经营表格", "url": "https://doc.weixin.qq.com/sheet/e3_only",
        "format": "workbook", "reader_id": admin.id, "enabled": True, "auto_apply": False, "auto_receipts": False,
        "presentation_only": True, "profiles": {}, "view_user_ids": [], "view_department_ids": []},
        revision="1", sheets=[sales(sales_row(3, "唯一原表合同", "源表客户", 100, received=30))], summary={})
    wb.sheets[0]["rows"][-1]["cells"][9] = 65  # Source discrepancy must not be silently corrected to 70.
    db.add(wb)
    dict_service.put(db, svc.CONFIG, "primary", {"enabled": True, "source_key": KEY})
    db.commit()
    yield wb, build_principal(admin)
    db.execute(delete(SysDict).where(SysDict.dict_type == svc.CONFIG))
    db.execute(delete(ContractWorkbook).where(ContractWorkbook.source_key == KEY))
    db.commit()


def test_only_source_values_not_seeded_ledgers(db, source_only, client, login):
    wb, p = source_only
    assert db.scalar(select(func.count()).select_from(BizContract)) > 0
    # Old reconciled values and links must be ignored as well as other ledgers.
    sheets = copy.deepcopy(wb.sheets)
    sheets[0]["rows"][-1]["record"] = {"amount": "99999999", "received": "8888888"}
    sheets[0]["rows"][-1]["target"] = {"id": 1}
    wb.sheets = [*sheets, older()]
    db.commit()
    for view in ("contracts", "collections"):
        response = client.get(f"{BASE}/{view}", headers=login("admin"))
        result = data(response)
        assert response.headers["cache-control"] == "no-store"
        assert result["total"] == 1
        item = result["items"][0]
        assert (item["name"], item["amount"], item["received"], item["outstanding"]) == ("唯一原表合同", "100.00", "30.00", "65.00")
        assert "target" not in item and "business_line" not in item
        assert any("之和不同" in issue for issue in item["issues"])
    board = data(client.get(f"{BASE}/board", headers=login("admin")))
    assert board["sheets"][0]["summary"]["amount"]["value"] == "100.00"
    for view in ("opportunities", "tender"):
        result = data(client.get(f"{BASE}/{view}", headers=login("admin")))
        assert result["active"] and not result["items"]  # Never use seeded opportunities/projects.


def test_missing_zero_text_negative_and_precision():
    rows = [sales_row(3, "空白合同", "客户", None), sales_row(4, "零额合同", "客户", 0),
            sales_row(5, "框架合同", "客户", "按月结算"), sales_row(6, "精确金额", "客户", 1069803.854),
            sales_row(7, "冲减", "客户", -25)]
    sheet = svc.Sheet(sales(*rows), "sales")
    assert [r["amount"] for r in sheet.items] == [None, "0.00", None, "1069803.854", "-25.00"]
    summary = sheet.summary()
    assert summary["count"] == 5 and summary["amount"]["numeric_count"] == 3
    assert summary["amount"]["value"] == "1069778.854"
    assert sheet.items[2]["amount_text"] == "按月结算"
    assert all(r["outstanding"] is None for r in sheet.items)
    assert svc.number(True) is None and svc.number("#VALUE!") is None
    assert svc.number("1.25万元") == Decimal("12500.00")


def test_tender_second_lot_and_total_preserve_precision():
    raw = tender()
    raw["rows"][1]["cells"][10] = 731101
    raw["rows"][2]["cells"][10] = 287118.5
    raw["rows"].extend([
        {"row": 4, "cells": [2, "负责人", "第二项目", "待开标", "待定", None, None, "移动", "甲", 1126109.32, 1069803.854]},
        {"row": 5, "cells": [None] * 10 + [{"value": 2088023.354, "formula": "=SUM(K2:K4)"}]},
    ])
    sheet = svc.Sheet(raw, "tender")
    assert (len(sheet.items), sheet.summary()["groups"]) == (3, 2)
    assert sheet.items[1]["name"] == "验收招标项目"
    assert sheet.summary()["amount"]["value"] == "2088023.354"
    assert sheet.controls() == [{"field": "amount", "label": "我方合同金额预估\n（减5个点）", "cell": "K5",
                                 "source": "2088023.354", "calculated": "2088023.354", "difference": "0.000", "matches": True}]


def test_merged_receipts_count_anchor_once_and_keep_child_cells():
    raw = sales(sales_row(3, "甲合同", "客户", 100, received=80), sales_row(4, "乙合同", "客户", 200))
    raw["merges"] = ["I3:I4"]
    sheet = svc.Sheet(raw, "sales")
    assert sheet.summary()["received"]["value"] == "80.00"
    assert sheet.items[1]["received"] is None
    assert sheet.items[1]["received_text"] == "合并金额，见 I3"
    cell = sheet.cell(4, 9)
    assert cell["value"] is None and cell["text"] == "80" and cell["inherited_from"] == "I3"


def test_source_add_edit_remove_move_and_no_ledger_writes(db, source_only, monkeypatch):
    wb, p = source_only
    before = [db.scalar(select(func.count()).select_from(m)) for m in (BizContract, BizOpportunity, BizPayment)]
    current = changing_source(monkeypatch, [sales(sales_row(3, "新增甲", "甲客户", 10), sales_row(4, "新增乙", "乙客户", 20))])
    current[0] = "2"
    assert sync.sync(db, KEY)["changed"]
    assert svc.page(db, p, "contracts")["total"] == 2
    # Delete one, move and rename the other, lower its amount: no stale identity
    # or old receipt can prevent the source truth from being presented.
    current[:] = ["3", [sales(sales_row(18, "改名且移行", "新客户", 5, received=1))]]
    sync.sync(db, KEY)
    result = svc.page(db, p, "contracts")
    assert result["total"] == 1
    assert (result["items"][0]["row"], result["items"][0]["name"], result["summary"]["amount"]["value"]) == (18, "改名且移行", "5.00")
    assert sync.sync(db, KEY)["changed"] is False
    assert [db.scalar(select(func.count()).select_from(m)) for m in (BizContract, BizOpportunity, BizPayment)] == before


def test_read_error_and_header_drift_keep_complete_snapshot(db, source_only, monkeypatch):
    wb, p = source_only
    before = copy.deepcopy(wb.sheets)
    raw = sales(sales_row(3, "不应发布", "客户", 99999))
    raw["rows"][0]["cells"][5] = "意外移动金额列"
    changing_source(monkeypatch, [raw])[0] = "2"
    with pytest.raises(BizError, match="表头变化"):
        sync.sync(db, KEY)
    assert wb.sheets == before and wb.revision == "1" and wb.last_error
    assert svc.page(db, p, "contracts")["source"]["stale"]
    def unauthorized(*args):
        raise BizError(40301, "机器人授权过期")
    monkeypatch.setattr(sync.source, "fetch_workbook", unauthorized)
    with pytest.raises(BizError, match="机器人授权过期"):
        sync.sync(db, KEY)
    assert svc.page(db, p, "contracts")["items"][0]["amount"] == "100.00"


def test_sync_accepts_sporadic_receipt_column_without_changing_totals(db, source_only, monkeypatch):
    wb, p = source_only
    row = sales_row(3, "新增列验收合同", "验收客户", 100, received=30)
    row["cells"][9] = 70
    row["cells"][13:15] = ["2026-03-08", "已核对原始单据"]
    raw = sales(row)
    raw["range"] = "A1:U30"
    for item in raw["rows"]:
        item["cells"].insert(13, {1: "小额零星回款", 3: 6}.get(item["row"]))
    current = changing_source(monkeypatch, [raw])
    current[0] = "2"
    assert sync.sync(db, KEY)["changed"]
    info = svc.page(db, p, "contracts")
    assert info["source"]["revision"] == "2" and not info["source"]["stale"]
    item = info["items"][0]
    assert (item["amount"], item["received"], item["outstanding"]) == ("100.00", "30.00", "70.00")
    assert (item["region"], item["note"]) == ("阳春", "已核对原始单据")
    projection = svc.projected_sheets(wb)[0]
    record = projection.rows[3]["record"]
    assert record["receipt_events"] == [{"date": "2026-03-08", "amount": "30.00"}]
    assert record["attachment_title"] == "合同原件"
    assert projection.cell(3, 14)["value"] == 6 and projection.cell(3, 17)["links"]
    assert projection.label(20) == "所属区域业绩"

    raw["rows"][0]["cells"][16] = "移位后无法识别的文件列"
    current[0] = "3"
    with pytest.raises(BizError, match="表头变化"):
        sync.sync(db, KEY)
    assert wb.revision == "2" and wb.sheets[0]["rows"][-1]["cells"][13] == 6


def test_permissions_revision_guard_and_no_fallback(db, source_only, client, login):
    wb, p = source_only
    assert client.get(f"{BASE}/contracts", headers=login("zhangzhenhua")).status_code == 403
    response = client.get(f"{BASE}/contracts/rows/sales-sheet/3", params={"revision": "1"}, headers=login("admin"))
    row = data(response)
    assert row["rows"][0]["cells"][5]["address"] == "F3"
    assert client.get(f"{BASE}/contracts/rows/sales-sheet/3", params={"revision": "old"}, headers=login("admin")).status_code == 409
    assert client.get(f"{BASE}/tender/rows/sales-sheet/3", params={"revision": "1"}, headers=login("admin")).status_code == 404
    wb.config = {**wb.config, "enabled": False}
    db.commit()
    assert data(client.get(f"{BASE}/contracts", headers=login("admin")))["active"] is True
    wb.sheets = []
    db.commit()
    assert client.get(f"{BASE}/contracts", headers=login("admin")).status_code == 400


def test_pagination_search_year_and_full_source_view(db, source_only):
    wb, p = source_only
    raw = sales(sales_row(3, "甲合同", "客户甲", 100), sales_row(4, "乙框架", "客户乙", None),
                sales_row(5, "丙合同", "客户丙", 50), sales_row(6, "丁合同", "客户丁", 50))
    raw["rows"][3]["cells"][7] = "待定"
    raw["rows"].append({"row": 8, "cells": ["合计", None, None, None, None, 200]})
    wb.sheets = [raw]
    db.commit()
    result = svc.page(db, p, "contracts", keyword="乙框架", year="undated", size=1)
    assert result["total"] == 1 and result["summary"]["amount"]["value"] is None
    assert svc.page(db, p, "contracts", year="2026")["total"] == 3
    assert svc.page(db, p, "contracts", page=99, size=1)["page"] == 3
    with pytest.raises(BizError, match="逐格原值"):
        svc.page(db, p, "contracts", raw=True)
    assert svc.page(db, p, "contracts")["sheet"]["controls"][0]["matches"]


def test_no_source_config_legacy_mode_is_explicit(db, client, login):
    db.execute(delete(SysDict).where(SysDict.dict_type == svc.CONFIG))
    db.commit()
    assert data(client.get(f"{BASE}/contracts", headers=login("admin"))) == {"active": False}


def test_pinned_document_does_not_fall_back(db, source_only):
    wb, p = source_only
    setting = dict_service.put(db, svc.CONFIG, "primary", {"enabled": True, "source_key": KEY, "docid": "original-doc"})
    db.commit()
    with pytest.raises(BizError, match="标识不一致"):
        svc.page(db, p, "contracts")


def test_reconfigure_preserves_source_only_mode(db, source_only, monkeypatch):
    wb, p = source_only
    wb.config = {**wb.config, "docid": "e3_only", "binding_id": "binding"}
    db.commit()
    monkeypatch.setattr(sync.cli, "_owned", lambda *args: {"binding_id": "binding"})
    sync.configure(db, KEY, title="仍是原表", url=wb.config["url"], reader_id=p.id,
                   auto_apply=True, auto_receipts=True)
    assert wb.config["presentation_only"]
    assert not wb.config["auto_apply"] and not wb.config["auto_receipts"]


def test_dashboard_is_module_aggregate_and_preserves_other_blocks(db, source_only, client, login, monkeypatch):
    from app.services import board_service as board
    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-11-16")
    raw = sales(sales_row(3, "本月合同", "客户", 300), sales_row(4, "年度合同", "客户", 100))
    raw["rows"][-2]["cells"][7] = "2026-11-04"
    raw["rows"][-1]["cells"][7] = "2026-02-02"
    wb.sheets = [raw, tender()]
    db.commit()
    ov = data(client.get("/api/v1/board/overview?period=2026-11", headers=login("admin")))
    for key in ("today", "week", "month", "year"):
        drill = ov["sign"][key]["drill"]["query"]
        rows = data(client.get(f"{BASE}/contracts", params=drill, headers=login("admin")))
        assert rows["total"] == ov["sign"][key]["count"]
        assert Decimal(rows["summary"]["amount"]["value"] or 0) == Decimal(ov["sign"][key]["amount"])
    assert ov["sign"]["year"]["amount"] == "400.00"
    assert ov["tender"]["bidding_count"] == 1
    assert ov["tender"]["bidding_amount"] == "285.00"  # Both lots.
    assert ov["payment"]["amount"] is None  # No implicit ledger fallback.
    assert ov["opportunity"]["month"]["count"] == 0
    from app.core.response import encode
    assert ov["key_projects"] == encode(board._key_projects(db, date(2026, 11, 16), p))
    assert ov["submission"]["weekly"]["required"] == board._submission_block(db, date(2026, 11, 16))["weekly"]["required"]
    assert Decimal(ov["profit"]["gross_profit"]) == board._profit_block(db, date(2026, 11, 16))["gross_profit"]
    history = data(client.get("/api/v1/board/monthly?year=2026", headers=login("admin")))
    assert Decimal(history["totals"]["sign_amount"]) == 400
    assert history["months"][10]["pay_amount"] is None
    assert client.get("/api/v1/board/overview", headers=login("zhangzhenhua")).status_code == 403


def test_actual_monthly_receipts_reconcile_and_forecasts_are_not_cash(db, source_only, monkeypatch):
    from app.services import workbook_metrics as metrics, workbook_board as board
    wb, p = source_only
    raw = sales(sales_row(3, "实际回款", "客户", 1000), sales_row(4, "预计回款", "客户", 500))
    raw["rows"][0]["cells"][11] = "11月回款进度"
    raw["rows"][-2]["cells"][11] = "11月10日已完成本月回款300.55元\n11-13"
    raw["rows"][-1]["cells"][11] = "预计11月回款500元，尚未收到"
    raw["rows"].append({"row": 8, "cells": [None] * 11 + [300.55]})
    wb.sheets = [raw, older()]
    db.commit()
    pay = board.payment(db, wb, date(2026, 11, 16))
    rows = svc.page(db, p, "collections", basis="monthly", period="2026-11")
    assert pay["amount"] == Decimal(rows["summary"]["received"]["value"]) == Decimal("300.55")
    assert rows["total"] == 1 and rows["items"][0]["receipt_cell"] == "L3"
    assert pay["daily"]["actual"][8] == 0 and pay["daily"]["actual"][9] == Decimal("300.55")
    assert metrics.collection_metrics(wb, "2026-10")["amount"] is None
    # Editing a total without matching source evidence must not publish an
    # invented receipt or report a partial sum as a complete monthly value.
    changed = copy.deepcopy(raw)
    changed["rows"][-1]["cells"][11] = 500
    wb.sheets = [changed, older()]
    db.commit()
    assert board.payment(db, wb, date(2026, 11, 16))["amount"] is None


def test_december_same_day_receipt_and_explicit_next_year_plan(db, source_only, monkeypatch):
    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-14")
    paid = sales_row(3, "当日签订并结清", "验收客户", 16050, received=16050)
    partial = sales_row(4, "分期合同", "验收客户", 500, received=200)
    earlier = sales_row(5, "历史签约当月结清", "验收客户", 700, received=700)
    paid["cells"][7], paid["cells"][9], paid["cells"][13] = "2026-12-10", 0, "2026-12-10"
    partial["cells"][7], partial["cells"][9], partial["cells"][13] = "2026-12-10", 300, "2026-12-10"
    earlier["cells"][7], earlier["cells"][9], earlier["cells"][13] = "2026-11-10", 0, "2026-12-10"
    raw = sales(paid, partial, earlier)
    history = older((3, "历史回款计划", 1000, "2025-01-02", 0, 1000))
    for sheet in (raw, history):
        sheet["rows"][0]["cells"][11:13] = ["12月回款进度", "27年1月达回款条件，应回款金额"]
    partial["cells"][11] = "已开票，预计12月可回款"
    history["rows"][2]["cells"][11:13] = ["预计12月回款，待支付", 123.45]
    raw["rows"].append({"row": 8, "cells": [None] * 12 + [0]})
    history["rows"].append({"row": 8, "cells": [None] * 12 + [123.45]})
    wb.sheets = [raw, history]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["sheet"]["warning"] is None
    assert page["current_receipts"] == {"period": "2026-12", "amount": "16050.00", "count": 1,
                                       "warning": None, "status": "ready"}
    [entry] = page["items"]
    assert (entry["date"], entry["received"], entry["receipt_cell"]) == ("2026-12-10", "16050.00", "N3")
    _, next_month = page["collection_cards"]
    assert (next_month["period"], next_month["amount"], next_month["count"]) == ("2027-01", "123.45", 1)

    with_progress = copy.deepcopy(raw)
    with_progress["rows"][2]["cells"][11] = "12月10日已回款 16,050 元"
    with_progress["rows"][-1]["cells"][11] = 16050
    wb.sheets = [with_progress, history]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["total"] == 1 and page["items"][0]["receipt_cell"] == "L3"

    without_date = copy.deepcopy(raw)
    without_date["rows"][2]["cells"][13] = None
    wb.sheets = [without_date, history]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["total"] == 0 and page["current_receipts"]["status"] == "unreported"
    assert page["current_receipts"]["amount"] is None and page["sheet"]["warning"] is None


def test_same_day_partial_receipt_with_confirmed_note_counts_once(db, source_only, monkeypatch):
    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-17")
    partial = sales_row(3, "项目部分到账", "验收客户", 196427.72, received=186606.33)
    partial["cells"][7:10] = ["2026-12-16", 186606.33, 9821.39]
    partial["cells"][13:15] = ["2026-12-16", "2026年12月16日回款186606.33元（95%款项）；剩余5%质保金未回款"]
    earlier = sales_row(4, "进度列已经核对的回款", "验收客户", 50, received=50)
    earlier["cells"][7:10] = ["2026-12-10", 50, 0]
    earlier["cells"][11], earlier["cells"][13] = "12月10日已回款50元", "2026-12-10"
    current = sales(partial, earlier)
    current["rows"][0]["cells"][11] = "12月回款进度"
    current["rows"].append({"row": 8, "cells": [None] * 11 + [50]})
    wb.sheets = [current, older()]
    db.commit()

    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "186656.33"
    assert page["total"] == 2 and not page["sheet"]["warning"]
    assert {r["receipt_cell"]: r["received"] for r in page["items"]} == {"N3": "186606.33", "L4": "50.00"}

    without_note = copy.deepcopy(current)
    without_note["rows"][2]["cells"][14] = None
    wb.sheets = [without_note, older()]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "50.00" and page["total"] == 1


def test_new_progress_formats_keep_corroborated_rows_when_subtotal_differs(db, source_only, monkeypatch):
    from app.services import workbook_metrics

    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-21")
    instalment = sales_row(3, "跨月分期合同", "验收客户", 1785400, received=1071240)
    instalment["cells"][7:10] = ["2026-08-13", 1071240, 714160]
    instalment["cells"][11] = "预计12月可回款110万（进度款）；12月18日收到535620元\n12-18"
    instalment["cells"][13:15] = [
        "2026-12-18", "2026年11月10日回款535620元；\n2026年12月18日回款535620元；"
    ]
    unplanned = sales_row(4, "计划外已收合同", "验收客户", 25215, received=25215)
    unplanned["cells"][7:10] = ["2026-12-17", 25215, 0]
    unplanned["cells"][11], unplanned["cells"][13] = "12月计划外回款25215元 12-17", "2026-12-17"
    sporadic = sales_row(5, "零星到账合同", "验收客户", 32160, received=32160)
    sporadic["cells"][7:10] = ["2026-03-16", 32160, 0]
    sporadic["cells"][11], sporadic["cells"][13] = "属小额零星回款32160元", "2026-12-18"
    forecast = sales_row(6, "仅预估合同", "验收客户", 500, received=0)
    forecast["cells"][11] = "预计12月18日收到500元"
    current = sales(instalment, unplanned, sporadic, forecast)
    current["rows"][0]["cells"][11] = "12月回款进度"
    sporadic_amount = {1: "小额零星回款", 5: 32160, 6: 500}
    for row in current["rows"]:
        row["cells"].insert(13, sporadic_amount.get(row["row"]))
    current["rows"].append({"row": 9, "cells": [None] * 11 + [592995]})
    wb.sheets = [current, older()]
    db.commit()

    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "592995.00" and page["current_receipts"]["status"] == "ready"
    assert [(r["receipt_cell"], r["date"], r["amount"]) for r in page["items"]] == [
        ("L3", "2026-12-18", "535620.00"), ("L4", "2026-12-17", "25215.00"), ("L5", "2026-12-18", "32160.00")
    ]

    mismatch = copy.deepcopy(current)
    mismatch["rows"][-1]["cells"][11] = 592635
    wb.sheets = [mismatch, older()]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "592995.00" and page["current_receipts"]["status"] == "ready"
    assert [row["receipt_cell"] for row in page["items"]] == ["P3", "O4", "O5"]
    assert page["sheet"]["warning"] is None and page["receipt_review"]["pending"] == 0
    assert page["sheet"]["controls"][0]["difference"] == "360.00"
    assert not page["sheet"]["controls"][0]["matches"]
    scoped = workbook_metrics.collection_metrics(wb, "2026-12", allowed_rows={("sales-sheet", 3)}, include_partial=True)
    assert scoped["amount"] == Decimal("535620.00") and scoped["controls"] == []
    assert "L9" not in scoped["note"] and "592,635" not in scoped["note"]


def test_dated_receipt_and_lower_subtotal_are_resolved_until_evidence_changes(db, source_only, client, login, monkeypatch):
    from app.services import workbook_board, report_service

    wb, principal = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")
    entry = sales_row(26, "智慧食堂合同", "江城学校", 190033.85, received=179768.36)
    entry["cells"][9] = 10265.49000000002
    entry["cells"][11] = "12月21日收到179768.36元\n12-21"
    entry["cells"][13:15] = ["2026-12-21", "12月21日收到179768.36元"]
    raw = sales(entry)
    raw["rows"][0]["cells"][11] = "12月回款进度"
    raw["rows"].append({"row": 86, "cells": [None] * 11 + [179408.36]})
    wb.sheets = [raw, older()]
    db.commit()

    endpoint = f"{BASE}/collections/receipt-review"
    headers, params = login("admin"), {"period": "2026-12"}
    result = data(client.get(endpoint, params=params, headers=headers))
    assert result["pending"] == 0 and result["handled"] == 1
    [item] = result["items"]
    assert item["automatic"] == {"count": 1, "bank_count": 0}
    assert item["decision"] is None and item["actions"] == []
    assert item["control"]["difference"] == "360.00" and item["cells"] == ["L86"]
    assert workbook_board.payment(db, wb, today())["amount"] == Decimal("179768.36")
    assert len(report_service.payments_between(db, date(2026, 12, 21), today())) == 1

    # Adding another independently substantiated receipt moves the total.
    moved = copy.deepcopy(raw)
    addition = sales_row(87, "新增回款合同", "甲学校", 1000, received=800)
    addition["cells"][9], addition["cells"][11] = 200, "12/21 已入账 800 元"
    addition["cells"][13] = "2026-12-21"
    moved["rows"][-1] = addition
    moved["rows"].append({"row": 88, "cells": [None] * 11 + [180208.36]})
    wb.sheets, wb.revision = [moved, older()], "2"
    db.commit()
    page = svc.page(db, principal, "collections", basis="current", unpaid_only=True)
    assert (page["total"], page["current_receipts"]["amount"], page["sheet"]["warning"]) == (2, "180568.36", None)
    result = data(client.get(endpoint, params=params, headers=headers))
    [item] = result["items"]
    assert result["pending"] == 0 and item["cells"] == ["L88"] and item["automatic"]["count"] == 2

    # A deliberate reopen is sticky for this evidence and can be resolved manually.
    reopened = data(client.post(f"{endpoint}/{item['key']}", params=params, headers=headers, json={
        "revision": "2", "action": "reopen", "reason": "复查原表明细",
    }))
    assert reopened["pending"] == 1 and "detail" in reopened["items"][0]["actions"]
    assert "automatic" not in data(client.get(endpoint, params=params, headers=headers))["items"][0]

    # No amount tolerance, row number or earlier decision can override a new conflict.
    changed = copy.deepcopy(moved)
    changed["rows"][2]["cells"][13] = "2026-12-20"
    wb.sheets, wb.revision = [changed, older()], "3"
    db.commit()
    page = svc.page(db, principal, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "800.00"
    assert page["current_receipts"]["status"] == "partial" and "L26" in page["sheet"]["warning"]

    higher = copy.deepcopy(moved)
    higher["rows"][-1]["cells"][11] = 180568.37
    wb.sheets, wb.revision = [higher, older()], "4"
    db.commit()
    page = svc.page(db, principal, "collections", basis="current", unpaid_only=True)
    assert page["receipt_review"]["pending"] == 1 and "相差 0.01 元" in page["sheet"]["warning"]


def test_bank_sync_updates_receipt_project_after_posting_without_reposting(db, source_only, monkeypatch):
    from app.models import FinLedgerEntry, FinLedgerImport, FinLedgerOnlineSource
    from app.services import finance_ledger_online as online, finance_ledger_sync as ledger_sync
    from tests.test_finance_ledger_online import BANK_COLUMNS, tab

    wb, principal = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-22")
    bank = FinLedgerOnlineSource(kind="bank_receipt", title="收款记录明细表", docid="receipt-project-label",
                                 legacy_filename="receipt-project-label.xlsx", reader_id=principal.id,
                                 binding_id="test", config={"first_period": "2026-01"}, enabled=True)
    db.add(bank)
    db.flush()
    contract = sales_row(26, "三方合作智慧食堂", "学校", 190033.85)
    contract["cells"][11] = "12月21日收到179768.36元\n12-21"
    sales_sheet = sales(contract)
    sales_sheet["rows"][0]["cells"][11] = "12月回款进度"
    sales_sheet["rows"].append({"row": 88, "cells": [None] * 11 + [179408.36]})
    wb.sheets = [sales_sheet, older()]
    payment = [1, "2026-12-21", "验收账户", "付款方", 179768.36, "", ""]
    ledger_sync.publish(db, bank, "10", [tab("2026", [BANK_COLUMNS, payment])])
    bank.summary = ledger_sync.public_summary(bank)  # pre-upgrade snapshot
    db.commit()
    posted = db.scalar(select(FinLedgerEntry).where(FinLedgerEntry.online_source_id == bank.id))
    original = dict(posted.values)

    def current():
        return svc.page(db, principal, "collections", basis="current", unpaid_only=True)

    assert current()["receipt_review"]["pending"] == 2
    version = "10"
    payment[-1] = "三方合作智慧食堂"

    def read(db, row, *, force=False):
        if version == row.source_version and not force:
            return version, None
        return version, [tab("2026", [BANK_COLUMNS, [None] * 7, payment])]

    monkeypatch.setattr(online, "read", read)
    assert ledger_sync.refresh(db, bank.id) == {}
    assert ledger_sync.refresh(db, bank.id) == {}
    page = current()
    [receipt] = page["items"]
    assert receipt["receipt_evidence"] == "bank" and "第 3 行" in receipt["receipt_evidence_label"]
    assert page["receipt_review"]["pending"] == 0 and page["current_receipts"]["amount"] == "179768.36"
    assert "bank_projects" not in ledger_sync.source_views(db, "bank_receipt")[0]["summary"]
    version, payment[-1] = "11", ""
    assert ledger_sync.refresh(db, bank.id)["counts"]["new"] == 0
    assert current()["receipt_review"]["pending"] == 2
    version, payment[-1] = "12", "三方合作智慧食堂"
    assert ledger_sync.refresh(db, bank.id)["counts"]["new"] == 0
    assert current()["receipt_review"]["pending"] == 0
    version, payment[4] = "13", 179408.36
    assert ledger_sync.refresh(db, bank.id)["counts"]["corrections"] == 1
    assert current()["total"] == 0 and current()["receipt_review"]["pending"] == 2
    db.refresh(posted)
    assert posted.values == original and posted.inflow == Decimal("179768.36")
    assert db.scalar(select(func.count()).select_from(FinLedgerEntry).where(FinLedgerEntry.online_source_id == bank.id)) == 1
    db.execute(delete(FinLedgerEntry).where(FinLedgerEntry.online_source_id == bank.id))
    db.execute(delete(FinLedgerImport).where(FinLedgerImport.id == posted.import_id))
    db.delete(bank)
    db.commit()


def test_completed_month_notes_reconcile_split_amounts_and_keep_verified_sheet_rows(db, source_only, monkeypatch):
    from app.services import report_service, workbook_metrics

    wb, p = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-16")
    paid = sales_row(3, "当天结清合同", "验收客户", 16050, received=16050)
    paid["cells"][7], paid["cells"][9], paid["cells"][13] = "2026-12-10", 0, "2026-12-10"
    current = sales(paid)
    past = older((3, "安装费验收", 301900, "2024-03-13", 292300, 9600),
                 (4, "分项回款验收", 306990, "2025-04-22", 288110, 18880),
                 (5, "计划还款", 500, "2025-04-22", 0, 500))
    for sheet in (current, past):
        sheet["rows"][0]["cells"][11] = "12月回款进度"
    past["rows"][0]["cells"][13:16] = ["小额零星回款", "备注", "文件"]
    past["rows"][2]["cells"][11] = "已完成12月回款：111160元安装费\n12-15"
    past["rows"][2]["cells"][14] = "2025年10月17日已回款181140元；2026年12月15日已回款111160元安装费"
    past["rows"][3]["cells"][11] = "已完成12月回款：集成1140元＋软件开发6780元\n12-15"
    past["rows"][3]["cells"][14] = "12月15日已回款7920元（未注明哪一年）"
    past["rows"][4]["cells"][11] = "已开票，预计12月回款500元\n12-15"
    past["rows"].append({"row": 8, "cells": [None] * 11 + [119080]})
    wb.sheets = [current, past]
    db.commit()

    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "135130.00"
    assert page["current_receipts"]["status"] == "ready" and page["sheet"]["warning"] is None
    assert [(r["receipt_cell"], r["date"], r["received"]) for r in page["items"]] == [
        ("N3", "2026-12-10", "16050.00"), ("L3", "2026-12-15", "111160.00"), ("L4", None, "7920.00")
    ]
    assert page["sheet"]["controls"][0]["source"] == "119080.00"
    first, last = date(2026, 12, 1), date(2026, 12, 31)
    monthly = report_service.payments_between(db, first, last, include_undated=True)
    assert len(monthly) == 3 and sum(row["amount"] for row in monthly) == Decimal("135130.00")
    assert monthly[-1]["payment_date"] is None
    assert report_service.payments_between(db, first, date(2026, 12, 7)) == []

    # A discrepancy retains corroborated receipts and holds progress-only rows for review.
    changed = copy.deepcopy(past)
    changed["rows"][-1]["cells"][11] = 119081
    wb.sheets = [current, changed]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["amount"] == "127210.00"
    assert page["current_receipts"]["status"] == "partial" and page["sheet"]["warning"]
    assert [row["receipt_cell"] for row in page["items"]] == ["N3", "O3"]
    assert workbook_metrics.collection_metrics(wb, "2026-12")["amount"] is None
    assert svc.page(db, p, "collections", basis="current", unpaid_only=True, sheet_id="older")["total"] == 1

    # A total that matches the readable line cannot clear an incomplete receipt note.
    incomplete = copy.deepcopy(past)
    incomplete["rows"][3]["cells"][11] = "已完成12月回款：金额待财务核对"
    incomplete["rows"][-1]["cells"][11] = 111160
    wb.sheets = [current, incomplete]
    db.commit()
    page = svc.page(db, p, "collections", basis="current", unpaid_only=True)
    assert page["current_receipts"]["status"] == "partial" and "L4" in page["sheet"]["warning"]
    assert [row["receipt_cell"] for row in page["items"]] == ["N3", "O3"]


def test_opportunity_new_date_is_source_date_not_import_time(db, source_only):
    from app.services import workbook_board as board
    wb, p = source_only
    raw = {"id": "market", "name": "5、市场商机", "range": "A1:I10", "merges": [], "rows": [
        {"row": 1, "cells": ["市场商机"]},
        {"row": 2, "cells": ["工单编号", "工单模板", "联系人", "责任人", "协同人", "工单状态", "工单主题", "发起时间", "描述"]},
        {"row": 4, "cells": ["id-1", "模板", "客户", "甲", "乙", "已接受", "旧商机", "2025-01-03", ""]},
        {"row": 5, "cells": ["id-2", "模板", "客户", "甲", "乙", "已接受", "本月商机", "2026-11-10", ""]}]}
    wb.sheets = [raw]
    db.commit()
    result = board.opportunities(wb, date(2026, 11, 16))
    assert result["month"]["count"] == 1
    assert result["month"]["amount"] is None
    assert result["funnel"][0]["count"] == 2
    drill = result["month"]["drill"]["query"]
    assert svc.page(db, p, "opportunities", sheet_id=drill["sheet"], start=drill["start"], end=drill["end"])["total"] == 1


@pytest.fixture
def market_source(db, source_only):
    wb, _ = source_only
    stamp = today().isoformat()
    old = (today().replace(day=1) - timedelta(days=1)).isoformat()
    serial = to_excel(datetime.combine(today(), time(16, 12, 34)))
    raw = {"id": "market", "name": "5、市场商机", "range": "A1:I9", "merges": [], "rows": [
        {"row": 1, "cells": ["市场商机"]},
        {"row": 2, "cells": ["工单编号", "工单模板", "联系人", "责任人", "协同人", "工单状态", "工单主题", "发起时间", "描述"]},
        {"row": 3, "cells": ["MT-01", "市场商机", "原表联系人", "原表责任人", "协同成员", "已接受",
                             {"rich_string": [{"value": "校园"}, {"value": "设备"}]}, serial, "=100+200"]},
        {"row": 4, "cells": ["MT-02", "市场商机", "另一个联系人", "另一个责任人", None, "待处理",
                             "历史设备", old, ""]},
        {"row": 5, "cells": ["MT-03", "市场商机", "原表联系人", "原表责任人", None, None,
                             "缺日期", None, ""]},
        {"row": 6, "cells": [None, "市场商机", "空行联系人", "空行责任人", None, "空行状态",
                             "非工单行", stamp, ""]}]}
    decoy = copy.deepcopy(raw)
    decoy.update(id="wrong-market", name="5、另一份商机")
    decoy["rows"][2]["cells"][3:7] = ["不在市场商机内", None, "旧阶段", "混入项目"]
    wb.sheets = [*wb.sheets, decoy, raw]
    db.commit()
    return wb, raw, decoy


def test_market_scope_period_and_filters_use_only_real_work_orders(db, market_source, client, login):
    from app.services import workbook_board

    wb, raw, decoy = market_source
    headers = login("admin")

    def listed(**params):
        return data(client.get(f"{BASE}/opportunities", params=params, headers=headers))

    result = listed(sheet="all")
    assert [s["name"] for s in result["sheets"]] == ["5、市场商机"]
    assert result["total"] == result["stats"]["total"] == 3
    assert {key: set(values) for key, values in result["options"].items()} == {
        "status": {"已接受", "待处理"}, "owner": {"另一个责任人", "原表责任人"},
        "contact": {"另一个联系人", "原表联系人"}}
    assert [r["sequence"] for r in result["items"]] == ["MT-01", "MT-02", "MT-03"]
    row = result["items"][0]
    assert (row["name"], row["template"], row["collaborator"], row["date"]) == (
        "校园设备", "市场商机", "协同成员", f"{today()} 16:12:34")
    assert "amount" not in row and "stage" not in row
    assert listed(keyword="校园", status="已接受", contact="原表联系人", owner="原表责任人")["total"] == 1
    assert listed(owner="不在市场商机内")["total"] == listed(status="赢单")["total"] == 0
    assert listed(start=str(today()), end=str(today()))["total"] == 1
    assert listed(page=2, size=1)["items"][0]["sequence"] == "MT-02"
    for key in ("month", "week"):
        drill = result["stats"][key]
        assert drill["count"] == listed(**drill["drill"]["query"])["total"] == 1 and drill["amount"] is None
    board = workbook_board.opportunities(wb, today())
    assert board["month"] == result["stats"]["month"]
    assert [(s["stage"], s["count"]) for s in board["funnel"]] == [("已接受", 1), ("待处理", 1)]
    assert client.get(f"{BASE}/opportunities", params={"sheet": decoy["id"]}, headers=headers).status_code == 404
    for sheet, row_number in ((decoy["id"], 3), (raw["id"], 6)):
        assert client.get(f"{BASE}/opportunities/rows/{sheet}/{row_number}",
                          params={"revision": wb.revision}, headers=headers).status_code == 404
    wb.sheets = [decoy]
    db.commit()
    unavailable = listed()
    assert unavailable["warning"] and not unavailable["items"] and not unavailable["options"]["owner"]


def test_market_export_matches_list_and_respects_scope(market_source, client, login):
    wb, raw, _ = market_source
    headers = login("admin")
    params = {"sheet": raw["id"], "revision": wb.revision, "owner": "原表责任人", "status": "已接受"}
    shown = data(client.get(f"{BASE}/opportunities", params=params, headers=headers))
    response = client.get(f"{BASE}/opportunities/export", params=params, headers=headers)
    assert response.status_code == 200
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    book = load_workbook(BytesIO(response.content), read_only=True)
    assert book.sheetnames == ["5、市场商机", "口径说明"]
    sheet = book["5、市场商机"]
    header, record = tuple(sheet.values)
    assert header == ("工单编号", "工单模板", "联系人", "责任人", "协同人", "工单状态", "工单主题", "发起时间", "描述")
    assert record == tuple(shown["items"][0][key] for key in (
        "sequence", "template", "contact", "owner", "collaborator", "progress", "name", "date", "note"))
    assert sheet["I2"].data_type == "s"
    book.close()
    path = f"{BASE}/opportunities/export"
    assert client.get(path, params={**params, "revision": "obsolete"}, headers=headers).status_code == 409
    assert client.get(path, params={**params, "sheet": "wrong-market"}, headers=headers).status_code == 404
    limited = client.get(path, params=params, headers=login("zhangzhenhua"))
    assert limited.is_success
    with BytesIO(limited.content) as content:
        exported = load_workbook(content, read_only=True)
        assert list(exported.worksheets[0].values) == [header]
        exported.close()


def test_portal_and_mcp_obey_same_source_permissions(db, source_only):
    from app.api.portal import Ctx
    from app.mcp_server.server import t_compare, t_executive_daily
    wb, admin = source_only
    other = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "zhangzhenhua")))
    assert "sign" not in Ctx(db, other).board
    assert "submission" in Ctx(db, other).board
    for fn in (t_compare, t_executive_daily):
        with pytest.raises(BizError) as error:
            fn(db, other)
        assert error.value.code == 40301

def test_monthly_receipt_review_uses_bank_evidence_then_keeps_confirmed_decisions(db, source_only, client, login, monkeypatch):
    from app.models import FinLedgerEntry, FinLedgerImport, FinLedgerOnlineSource, WorkbookCollectionReceiptReview
    from tests.conftest import collection_menu

    wb, principal = source_only
    monkeypatch.setenv("FAKE_TODAY", "2026-12-21")
    bank = FinLedgerOnlineSource(kind="bank_receipt", title="收款记录明细表", docid="monthly-proof",
                                 legacy_filename="weekly.xlsx", reader_id=principal.id, binding_id="x",
                                 config={}, enabled=True, source_version="20")
    batch = FinLedgerImport(token="monthly-proof", owner_id=principal.id, filename="weekly.xlsx", draft={})
    db.add_all([bank, batch])
    db.flush()

    matched = sales_row(3, "银行唯一合同", "银行甲", 1000)
    rejected = sales_row(4, "银行多笔合同", "银行乙", 1000)
    other = sales_row(5, "纯预估合同", "银行丙", 1000)
    proposal = sales_row(6, "预填核对合同", "银行丁", 1000)
    employee = db.scalar(select(SysUser).where(SysUser.wecom_userid == "zhangzhenhua"))
    rejected["cells"][3] = employee.name
    matched["cells"][11] = "2026-12-18 首期款已入账，实收 0.02 万元"
    rejected["cells"][11] = "12/18 到款 50 元"
    other["cells"][11] = "预计 12/18 入账 100 元"
    proposal["cells"][11] = "实收已登记，金额依凭证"
    raw = sales(matched, rejected, other, proposal)
    raw["rows"][0]["cells"][11] = "12月回款进度"
    raw["rows"].append({"row": 9, "cells": [None] * 11 + [259]})
    wb.sheets = [raw, older()]

    for n, (contract, value) in enumerate([
        (matched, 200), (matched, 200), (rejected, 50), (rejected, 50), (other, 100)
    ], 20):
        db.add(FinLedgerEntry(import_id=batch.id, source_sheet="2026", source_row=n, kind="bank_receipt",
                              identity=f"review-{n}", signature="review", ledger_date=date(2026, 12, 18),
                              period="2026-12", search_text="", inflow=value, values={"project": contract["cells"][1]},
                              online_source_id=bank.id))
    # The bank sync reported a correction at row 20. Its previous posted value
    # cannot collide with the uniquely verified bank entry at row 21.
    bank.summary = {"counts": {"corrections": 1}, "issues": [{"sheet": "2026", "row": 20}]}
    db.commit()

    admin = login("admin")
    endpoint = f"{BASE}/collections/receipt-review"
    month = {"period": "2026-12"}
    queue = data(client.get(endpoint, params=month, headers=admin))
    assert queue["pending"] == 3 and queue["can_manage"]
    assert {item["kind"] for item in queue["items"]} == {"remark", "control"}
    assert {item["name"] for item in queue["items"] if item["kind"] == "remark"} == {"银行多笔合同", "预填核对合同"}
    control = next(item for item in queue["items"] if item["kind"] == "control")
    assert not control["actions"]
    incoming = data(client.get(f"{BASE}/collections", params={"basis": "current"}, headers=admin))
    [receipt] = incoming["items"]
    assert (receipt["name"], receipt["received"], receipt["date"], receipt["receipt_evidence"]) == (
        "银行唯一合同", "200.00", "2026-12-18", "bank")
    assert "第 21 行" in receipt["receipt_evidence_label"]

    def save(item, action, reason="对照银行凭证确认", payments=None, auth=admin, revision=None):
        return client.post(f"{endpoint}/{item['key']}", params=month, headers=auth,
                           json={"revision": revision or queue["revision"], "expected_review_id": item["version"],
                                 "action": action, "reason": reason, "payments": payments or []})

    first = next(item for item in queue["items"] if item.get("name") == "银行多笔合同")
    with collection_menu(db, employee):
        scoped = data(client.get(endpoint, params=month, headers=login("zhangzhenhua")))
        assert [item["name"] for item in scoped["items"]] == ["银行多笔合同"]
        assert not scoped["can_manage"] and scoped["source_url"] is None
        assert save(first, "exclude", auth=login("zhangzhenhua")).status_code == 403

    assert save(control, "detail").status_code == 400
    assert save(first, "confirm", payments=[{"date": "2026-11-18", "amount": "50.00"}]).status_code == 400
    queue = data(save(first, "confirm", payments=[{"date": "2026-12-18", "amount": "50.00"}]))
    assert save(first, "exclude").status_code == 409
    other_item = next(item for item in queue["items"] if item.get("name") == "预填核对合同")
    queue = data(save(other_item, "exclude", "凭证显示为预估"))
    assert queue["pending"] == 1 and queue["handled"] == 2
    control = next(item for item in queue["items"] if item["kind"] == "control")
    assert Decimal(control["control"]["difference"]) == Decimal("-9")
    queue = data(save(control, "detail", "逐笔核实，共 250 元"))
    assert queue["pending"] == 0 and queue["handled"] == 3
    assert next(item["decision"] for item in queue["items"] if item["kind"] == "control")["author"] == principal.user.name
    report = svc.page(db, principal, "collections", basis="current", unpaid_only=True)
    assert report["current_receipts"]["amount"] == "250.00"
    assert report["current_receipts"]["status"] == "ready" and not report["sheet"]["warning"]
    assert [r["receipt_evidence"] for r in report["items"]] == ["bank", "manual"]
    assert wb.sheets == [raw, older()]
    assert db.scalar(select(func.count()).select_from(WorkbookCollectionReceiptReview)) == 3

    wb.revision = "2"
    db.commit()
    new_queue = data(client.get(endpoint, params=month, headers=admin))
    control = next(item for item in new_queue["items"] if item["kind"] == "control")
    assert new_queue["handled"] == 3 and save(control, "reopen", revision="1").status_code == 409
    queue = data(save(control, "reopen", revision="2"))
    current = next(item for item in queue["items"] if item["kind"] == "control")
    assert queue["pending"] == 1 and current["decision"] is None and current["version"] > control["version"]
    queue = data(save(current, "detail", revision="2"))

    changed = copy.deepcopy(raw)
    changed["rows"][3]["cells"][11] = "12/18 入账 70 元"
    wb.sheets, wb.revision = [changed, older()], "3"
    db.commit()
    queue = data(client.get(endpoint, params=month, headers=admin))
    assert queue["pending"] == 2 and queue["handled"] == 1
    latest = svc.page(db, principal, "collections", basis="current", unpaid_only=True)
    assert latest["current_receipts"]["amount"] == "200.00"
    assert latest["current_receipts"]["status"] == "partial"

    db.execute(delete(FinLedgerEntry).where(FinLedgerEntry.import_id == batch.id))
    db.delete(batch)
    db.delete(bank)
    db.commit()


def test_unfamiliar_completion_needs_unique_bank_confirmation():
    from app.services.workbook_metrics import _progress_evidence

    parse = lambda remark: _progress_evidence(remark, "2026-12", [], None)
    assert parse("2026/12/18 已入账 2 万元") == ([], [("2026-12-18", Decimal(20000))])
    assert parse("12月18号预估到账200元，后续尚未收到") == ([], [])
    assert parse("12/18 已实收 900") == ([], [(None, None)])
    assert parse("11/18 已入账 200 元") == ([], [])
    assert parse("12月32日收讫 200 元") == ([], [(None, None)])


def test_single_payment_requires_consistent_completed_evidence():
    from app.services.workbook_metrics import _single_payment_matches

    event = ("2026-12-21", Decimal("179768.36"))
    dated = "12月21日收到179768.36元"
    assert _single_payment_matches("本月已收款179768.36元", dated, "2026-12", event)
    assert not _single_payment_matches(dated, "2025年" + dated, "2026-12", event)
    assert not _single_payment_matches(dated, "12月21日收到10000元", "2026-12", event)
    assert not _single_payment_matches("预计" + dated, dated, "2026-12", event)
    assert not _single_payment_matches(dated, "尚未收到", "2026-12", event)
    assert not _single_payment_matches(dated + "；" + dated, "", "2026-12", event)
