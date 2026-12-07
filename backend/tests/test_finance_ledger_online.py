"""The online original can extend its ledger without reimporting the XLSX history."""
from copy import deepcopy
from contextlib import contextmanager

import pytest
from openpyxl.utils.cell import get_column_letter
from sqlalchemy import select, text

from app.core.response import BizError
from app.models import FinLedgerOnlineSource, SysUser
from app.services import finance_ledger_online as online, finance_ledger_sync as sync
from conftest import data, deletion_body
from test_finance_ledgers import API, confirm, show, upload, workbook

BANK_COLUMNS = ["序号", "收款日期", "收款银行", "汇款公司", "收入金额", "摘要", "项目"]


def tab(name, rows, ident=None):
    end = get_column_letter(max(map(len, rows)))
    return {"id": ident or name, "name": name, "range": f"A1:{end}{len(rows)}",
            "rows": [{"row": number, "cells": cells} for number, cells in enumerate(rows, 1)]}


def configured(db, filename, kind, uid):
    row = FinLedgerOnlineSource(kind=kind, docid=f"e3_test_{kind}", title="验收企微原表", legacy_filename=filename,
                                reader_id=uid, binding_id="0" * 32, enabled=True, config={"first_period": "2026-01"})
    db.add(row)
    db.commit()
    return row


def import_legacy(client, headers, filename, kind, sheets):
    batch = data(upload(client, headers, kind, workbook(sheets), filename))
    assert data(confirm(client, headers, batch))["inserted"] > 0


def test_original_bank_history_stays_intact_and_only_new_rows_are_added(client, login, db, monkeypatch):
    headers = login("chenjing")
    owner_id = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    filename = "验收_银行收入导出.xlsx"
    bank = "同步测试账户"
    old = [1, "2026-06-01", bank, "历史匹配", 10.15, "原摘要", "甲"]
    missing = [2, "2026-06-02", bank, "未能对应", 20, "", ""]
    import_legacy(client, headers, filename, "bank_receipt", {"2026": [BANK_COLUMNS, old, missing]})
    import_legacy(client, headers, "另一原件.xlsx", "bank_receipt", {
        "2026": [BANK_COLUMNS, [1, "2026-06-01", bank, "独立手工行", 12, "", ""]],
    })
    prior = {r["values"]["payer"]: r["id"] for r in show(client, headers, "bank_receipt", account=bank)["items"]}
    original = db.execute(text("SELECT to_jsonb(e) FROM fin_ledger_entry e WHERE id = :id"),
                          {"id": prior["历史匹配"]}).scalar_one()
    source = configured(db, filename, "bank_receipt", owner_id)
    current = tab("2026", [BANK_COLUMNS, old, missing, [3, "2026-06-03", bank, "新增到账", 30]])
    version, tabs = "101", [current]
    monkeypatch.setattr(online, "read", lambda db, row, **kwargs: (version, tabs if row.source_version != version else None))
    result = sync.refresh(db, source.id)["counts"]
    assert (result["verified_legacy"], result["existing"], result["new"]) == (2, 2, 1)
    assert sync.refresh(db, source.id) == {}
    assert show(client, headers, "bank_receipt", account=bank)["total"] == 4

    # Compare original corrections while keeping the posted amounts and all metadata.
    version = "102"
    tabs = [tab("2026", [BANK_COLUMNS, [1, "2026-06-01", bank, "历史匹配", 11.15, "新摘要", "甲"],
                         [2, "2026-06-02", bank, "可能是调整", 21],
                         [3, "2026-06-03", bank, "新增到账", 30],
                         [4, "2026-06-04", bank, "追加", 40],
                         [5, "2026-06-05", bank, None, 60]])]
    result = sync.refresh(db, source.id)["counts"]
    assert (result["corrections"], result["new"], result["missing"], result["conflicts"], result["invalid"]) == (1, 1, 1, 1, 1)
    posted = show(client, headers, "bank_receipt", account=bank)
    assert posted["total"] == 5 and posted["totals"]["inflow"] == "112.15"
    matched = next(r for r in posted["items"] if r["id"] == prior["历史匹配"])
    assert matched["values"]["net"] == "10.15"
    assert matched["source"]["filename"] == filename and matched["source"]["online"] is None
    added = next(r for r in posted["items"] if r["values"]["payer"] == "追加")
    assert added["source"]["online"]["row"] == 5
    assert db.execute(text("SELECT to_jsonb(e) FROM fin_ledger_entry e WHERE id = :id"),
                      {"id": matched["id"]}).scalar_one() == original
    provenance = data(client.get(f"{API}/sources", headers=headers, params={"kind": "bank_receipt"}))
    assert provenance["online"][0]["source_version"] == version
    assert any(row["filename"] == "另一原件.xlsx" for row in provenance["imports"])
    assert client.get(f"{API}/sources", headers=login("yangyue"), params={"kind": "bank_receipt"}).status_code == 403

    def denied(*args, **kwargs):
        raise BizError(40301, "企微授权失效")

    monkeypatch.setattr(online, "read", denied)
    assert sync.scheduled(db, source.id)["status"] == "failed"
    db.refresh(source)
    assert source.source_version == "102" and source.last_error == "企微授权失效"
    assert show(client, headers, "bank_receipt", account=bank)["totals"]["inflow"] == "112.15"


def test_month_tabs_use_cash_formulas_and_preserve_allocations_and_manual_removal(client, login, db):
    headers = login("chenjing")
    owner_id = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    filename = "示例现金账户现金日记账.xlsx"
    labels = ["序号", "日期", "对方科目", "申请编号", "摘要", "收入金额", "支付金额", "结余金额", "备注"]
    june = [labels, [1, None, None, None, "上月结转", None, None, 30],
            [2, "2024-06-04", "示例账户", "001", "纸张", None, 10, 20]]
    import_legacy(client, headers, filename, "cash_journal", {"202406": june})
    source = configured(db, filename, "cash_journal", owner_id)
    cells = deepcopy(june)
    cells[-1][7] = {"value": 20.00000000000001, "formula": "=H2-G3"}
    cells.append([3, None, None, None, None, None, None, {"value": 20, "formula": "=H3"}])
    fresh = [tab("202406", cells), tab("202407", [labels, [1, None, None, None, "上月结转", None, None, 20],
                                                 [2, "2024-07-01", "补现金", None, "收入", 8, None, 28]])]
    summary = sync.publish(db, source, "90", fresh, first=True)["counts"]
    assert (summary["new"], summary["verified_legacy"], summary["placeholders"]) == (2, 2, 1)
    db.commit()
    old = show(client, headers, "cash_journal", keyword="纸张")["items"][0]
    assert data(client.patch(f"{API}/entries/{old['id']}/project", headers=headers, json={"project": "手工归集"}))["values"]["project"] == "手工归集"
    july = show(client, headers, "cash_journal", period="2024-07", direction="income")["items"][0]
    assert data(client.request("DELETE", f"{API}/entries/{july['id']}", headers=headers, json=deletion_body()))["removed"] == 1
    cells[2][6:8] = [12, {"value": 18.00000000000001, "formula": "=H2-G3"}]
    summary = sync.publish(db, source, "91", [tab("202406", cells[:3]), fresh[1]])["counts"]
    assert summary["removed"] == 1 and summary["corrections"] == 1 and summary["new"] == 0
    db.commit()
    posted = show(client, headers, "cash_journal", keyword="纸张")["items"][0]
    assert posted["id"] == old["id"] and posted["values"]["payment"] == "10.00"
    assert posted["values"]["project"] == "手工归集"
    assert show(client, headers, "cash_journal", period="2024-07", direction="income")["total"] == 0


def test_collection_inherits_dates_only_from_explicit_source_merges(client, login, db, monkeypatch):
    headers = login("chenjing")
    owner_id = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    filename = "验收已收明细_合并收款日.xlsx"
    name = "2024年已收"
    columns = ["开票日期", "开票单位", "名称", "收款日期", "收款金额", "备注"]
    top = ["2024/8/1", "示例单位", "验收收款甲", "2024/8/10", 300, ""]
    underneath = ["2024/8/1", "示例单位", "验收收款乙", "2024/8/10", 500, ""]
    import_legacy(client, headers, filename, "collection_receipt", {name: [columns, top, underneath]})
    before = {r["id"]: r for r in show(client, headers, "collection_receipt", keyword="验收收款")["items"]}
    beneath_merge = [*underneath]
    beneath_merge[3] = ""
    snapshot = tab(name, [columns, top, beneath_merge,
                         ["2024/8/3", "示例单位", "验收收款新增甲", "2024/8/15", 60, ""],
                         ["2024/8/3", "示例单位", "验收收款新增乙", "", 90, ""],
                         ["2024/8/3", "示例单位", "验收收款日期缺失", "", 110, ""]])
    snapshot["merges"] = ["D2:D3", "D4:D5"]
    source = configured(db, filename, "collection_receipt", owner_id)
    source.config = {"first_period": "2024-01"}
    db.commit()

    @contextmanager
    def mock_request(*args):
        yield None, None

    def mock_workbook(fetch, docid, previous, *, include_merges, select_sheets, max_sheets):
        assert include_merges
        return "2", select_sheets([snapshot]) if previous != "2" else None

    monkeypatch.setattr(online, "authorized_reader", lambda *args: None)
    monkeypatch.setattr(online.reader, "_request", mock_request)
    monkeypatch.setattr(online.workbook, "read_online", mock_workbook)
    counts = sync.refresh(db, source.id)["counts"]
    assert (counts["verified_legacy"], counts["missing"], counts["invalid"], counts["new"]) == (2, 0, 1, 2)
    assert sync.refresh(db, source.id) == {}
    posted = show(client, headers, "collection_receipt", keyword="验收收款")
    assert posted["total"] == 4 and posted["totals"]["inflow"] == "950.00"
    assert {r["id"]: r for r in posted["items"] if r["id"] in before} == before
    inherited = next(r for r in posted["items"] if r["values"]["name"] == "验收收款新增乙")
    assert inherited["values"]["date"] == "2024-08-15"
    assert inherited["source"]["online"]["row"] == 5


def test_known_period_and_exact_named_tabs_reject_invalid_source(db):
    owner_id = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "chenjing"))
    source = configured(db, "历史导出_仅供测试.xlsx", "bank_expense", owner_id)
    sheets = [{"id": "first", "name": "2026年"}, {"id": "second", "name": "2027年"},
              {"id": "old", "name": "2025年"}, {"id": "notes", "name": "银行统计"}]
    assert [item["id"] for item in online.source_tabs(source, sheets)] == ["first", "second"]
    with pytest.raises(BizError, match="表头"):
        online.prepared_rows(source, [tab("2026年", [["标题"], ["日期", "项目"]])])
    source.config = {"tabs": ["已确认子表"], "first_period": "2026-01"}
    with pytest.raises(BizError, match="找不到"):
        online.source_tabs(source, sheets)
