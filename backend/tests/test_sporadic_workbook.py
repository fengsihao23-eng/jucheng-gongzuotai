from copy import deepcopy
import json
from uuid import uuid4

from sqlalchemy import delete, func, select

from app.core.data_sync import SYNC_MINUTES
from app.core.response import BizError
from app.jobs.contracts import sync_workbooks
from app.models import BizPayment, FinReceipt, WorkbookCollectionProgress, WorkbookCollectionRequest
from app.services import contract_workbook_source
from tests.conftest import data
from tests.test_business_workbook import BASE, sales_row, source_only  # noqa: F401
from tests.test_contract_workbook import changing_source, older, sales

SPORADIC = f"{BASE}/collections/sporadic"


def columns(sheet, amounts):
    head = sheet["rows"][0]["cells"]
    head[10:13] = ["10月预计可回款金额", "10月回款进度", "11月达回款条件，应回款金额"]
    if sheet["id"] == "older":
        head[13:15] = ["备注", "文件"]
    for row in sheet["rows"]:
        row["cells"].insert(13, "小额零星\n回款" if row["row"] == 1 else amounts.get(row["row"]))
    return sheet


def sample_workbook():
    current = columns(sales(sales_row(3, "校园网络验收合同", "演示第一中学", 90000, raw_code="SPOR-1", received=30000),
                            sales_row(4, "多媒体教室扩容项目", "演示实验学校", 60000, raw_code="SPOR-2", received=60000),
                            sales_row(5, "待核对计划", "演示中心学校", 100),
                            sales_row(6, "仅有零星回款的项目", "", None)),
                      {3: "¥10,800", 4: {"formula": "=30000+2160", "value": 32160},
                       5: {"formula": "=NA()", "error": "#N/A"}, 6: 0})
    current["rows"][2]["cells"][9:13] = [60000, 17000, "10月12日已回款4000元", 7000]
    current["rows"][3]["cells"][9:13] = [0, 12000, "10月18日已回款6000元", 3000]
    current["rows"].append({"row": 9, "cells": [None] * 10 + [29000, 10000, 10000, 42960]})
    previous = columns(older((3, "校园视频项目尾款", 35000, "2025-02-01", 10000, 25000),
                             (4, "设备维护合同调整", 15000, "2025-10-08", 4000, 11000)),
                       {3: 9800, 4: "-100.25"})
    previous["rows"][2]["cells"][10:13] = [3000, "10月14日已回款2000元", 900]
    previous["rows"][2]["cells"][14:16] = ["历史合同办结备注", {"value": "历史合同附件", "link": "https://drive.weixin.qq.com/s?k=sample"}]
    previous["rows"].append({"row": 9, "cells": [None] * 10 + [3000, 2000, 900, 9699.75]})
    unrelated = columns(older((3, "第三张子表项目", 10, "2025-02-01", 0, 10), profile="longterm"), {3: 999999})
    return [current, previous, unrelated]


def test_scheduled_sync_reads_only_sporadic_cells_and_preserves_financial_totals(db, source_only, client, login, monkeypatch):
    book, _ = source_only
    tabs = sample_workbook()
    current = changing_source(monkeypatch, tabs)
    current[0] = "sporadic-2"
    admin = login("admin")

    def read(url=SPORADIC, **params):
        return data(client.get(url, params=params, headers=admin))

    def financial_totals():
        result = read(f"{BASE}/collections", basis="current", unpaid_only=True)
        return (result["overall_summary"], result["current_receipts"], result["collection_cards"],
                read(f"{BASE}/contracts")["summary"],
                db.scalar(select(func.count()).select_from(BizPayment)),
                db.scalar(select(func.count()).select_from(FinReceipt)))

    assert sync_workbooks(db, {})["status"] == "success"
    first = read(size=2)
    assert first["source"]["revision"] == "sporadic-2" and first["source"]["poll_minutes"] == SYNC_MINUTES
    assert not first["source"]["stale"] and first["source"]["enabled"]
    assert first["total"] == 5 and first["amount"] == "52659.75" and len(first["items"]) == 2
    assert [(r["cell"], r["amount"]) for r in first["items"]] == [("N3", "10800.00"), ("N4", "32160.00")]
    assert {s["id"]: s["column"] for s in first["sheets"]} == {"sales-sheet": "N", "older": "N"}
    assert len(first["warnings"]) == 1 and "公式异常" in first["warnings"][0]
    assert read(size=2, page=2)["items"][0]["amount"] == "0.00"
    assert read(sheet="older")["amount"] == "9699.75"
    assert read(keyword="实验学校")["amount"] == "32160.00"
    assert read(keyword="第三张")["total"] == 0
    assert read(f"{BASE}/collections", keyword="32160")["total"] == 0
    assert client.get(SPORADIC, params={"sheet": "longterm"}, headers=admin).status_code == 404
    assert data(client.get(SPORADIC, headers=login("zhangzhenhua")))["total"] == 0

    old_details = read(f"{BASE}/collections/items/older/3/report", revision="sporadic-2")
    assert old_details["notes"] == ["历史合同办结备注"] and old_details["attachments"][0]["filename"] == "历史合同附件"
    baseline = financial_totals()
    assert baseline[1]["amount"] == "12000.00" and baseline[2][0]["amount"] == "32000.00"

    current[0] = "sporadic-3"
    tabs[0]["rows"][2]["cells"][13] = 11111.75
    tabs[1]["rows"][2]["cells"][13] = None
    assert sync_workbooks(db, {})["status"] == "success"
    second = read()
    assert second["source"]["revision"] == "sporadic-3" and second["total"] == 4 and second["amount"] == "43171.50"
    assert financial_totals() == baseline

    def expired(*args):
        raise BizError(40301, "企微机器人文档授权已过期", data={"authorization_url": "https://work.weixin.qq.com/sample"})

    monkeypatch.setattr(contract_workbook_source, "fetch_workbook", expired)
    assert sync_workbooks(db, {})["status"] == "failed"
    stale = read()
    assert stale["source"]["authorization_required"] and stale["source"]["stale"]
    assert stale["source"]["revision"] == book.revision == "sporadic-3" and stale["items"] == second["items"]


def test_identifies_shifted_and_merged_cells_without_partial_combined_total(db, source_only, client, login):
    book, _ = source_only
    current, previous, _ = sample_workbook()
    current["merges"] = ["N3:N4"]
    previous["rows"][0]["cells"][13] = None
    header = previous["rows"][1]["cells"]
    header.extend([None] * (16 - len(header)) + ["小额零星回款"])
    for row in previous["rows"][2:]:
        while len(row["cells"]) < 17:
            row["cells"].append(None)
        row["cells"][16], row["cells"][13] = row["cells"][13], None
    book.sheets = [current, previous]
    db.commit()
    admin = login("admin")
    result = data(client.get(SPORADIC, headers=admin))
    assert {s["id"]: s["column"] for s in result["sheets"]} == {"sales-sheet": "N", "older": "Q"}
    assert result["total"] == 4 and result["amount"] == "20499.75"
    assert "N4" not in {row["cell"] for row in result["items"]}

    changed = deepcopy(book.sheets)
    changed[1]["rows"][0]["cells"][13] = "小额零星回款"
    book.sheets = changed
    db.commit()
    incomplete = data(client.get(SPORADIC, headers=admin))
    assert incomplete["amount"] is None and incomplete["total"] == 2
    assert any("存在多个" in message for message in incomplete["warnings"])
    only_sales = data(client.get(SPORADIC, params={"sheet": "sales-sheet"}, headers=admin))
    assert only_sales["amount"] == "10800.00"


def test_sporadic_feedback_shares_contract_timeline_and_survives_source_row_move(db, source_only, client, login):
    book, _ = source_only
    book.sheets = sample_workbook()
    db.commit()
    admin = login("admin")
    followup = "/api/v1/record-followups/workbook-sporadic/3"
    params = {"sheet": "sales-sheet", "revision": "1"}
    initial = data(client.get(followup, params=params, headers=admin))
    assert {fact["label"]: fact["value"] for fact in initial["record"]["facts"]}["小额零星回款（元）"] == "10800.00"
    assert client.get(followup, params=params, headers=login("zhangzhenhua")).status_code == 404
    saved = data(client.post(followup, params=params, headers=admin, json={
        "action": "progress", "status": "doing", "content": "已核对零星回款事项", "client_id": str(uuid4()),
        "expected_progress": initial["progress_revision"],
    }))
    assert saved["latest"]["content"] == "已核对零星回款事项"
    main = "/api/v1/record-followups/workbook-collections/3"
    assert data(client.get(main, params=params, headers=admin))["latest"]["content"] == saved["latest"]["content"]
    assert data(client.get(main, params={**params, "sheet": "older"}, headers=admin))["latest"] is None
    assert client.post(main, params=params, headers=admin, json={
        "action": "progress", "status": "doing", "content": "过期提交", "client_id": str(uuid4()),
        "expected_progress": initial["progress_revision"],
    }).status_code == 409
    data(client.post(main, params=params, headers=admin, json={
        "action": "note", "content": "主表补充说明", "client_id": str(uuid4()),
    }))
    assert [row["content"] for row in data(client.get(followup, params=params, headers=admin))["items"]] == [
        "主表补充说明", "已核对零星回款事项"]
    first = data(client.get(SPORADIC, headers=admin))["items"][0]
    assert first["latest_discussion"]["content"] == "主表补充说明"
    assert first["latest_feedback"]["content"] == "已核对零星回款事项"
    assert data(client.get("/api/v1/collections/sporadic", headers=admin))["total"] == 0

    changed = deepcopy(book.sheets)
    changed[0]["rows"][2]["row"] = 10
    changed[0]["rows"][2]["cells"][13] = 13000
    book.sheets, book.revision = changed, "moved-sporadic"
    db.commit()
    assert client.get(followup, params=params, headers=admin).status_code == 409
    rows = data(client.get(SPORADIC, headers=admin))["items"]
    [moved] = [item for item in rows if item["cell"] == "N10"]
    assert moved["amount"] == "13000.00" and moved["latest_feedback"]["content"] == saved["latest"]["content"]


def test_execution_and_sporadic_feedback_are_bidirectional_across_reports(db, source_only, client, login, monkeypatch):
    from app.integration import llm

    monkeypatch.setattr(llm, "complete", lambda **kw: None)
    book, _ = source_only
    book.sheets = sample_workbook()
    db.commit()
    admin = login("admin")
    endpoint = f"{BASE}/collections/items/sales-sheet/3"
    timeline = "/api/v1/record-followups/workbook-sporadic/3"
    params = {"sheet": "sales-sheet", "revision": "1"}
    before = data(client.get(timeline, params=params, headers=admin))
    body = {"revision": "1", "stage": "approval", "content": "已交付款申请", "expected_on": "2026-11-02",
            "expected_progress_id": None, "expected_shared_id": None}
    files = {"files": ("审核单.txt", b"approval", "text/plain")}
    try:
        saved = data(client.post(endpoint + "/execution", headers=admin, data={"payload": json.dumps(body)}, files=files))
        listed = data(client.get(SPORADIC, headers=admin))
        assert listed["items"][0]["latest_feedback"]["content"] == body["content"]
        history = data(client.get(timeline, params=params, headers=admin))
        assert history["latest"]["content"] == body["content"] and len(history["legacy"]) == 1
        assert history["latest"]["expected_on"] == body["expected_on"]
        url = history["latest"]["attachments"][0]["url"]
        assert client.get(url, headers=admin).content == b"approval"
        assert client.get(url, headers=login("zhangzhenhua")).status_code == 404
        feedback = {"action": "progress", "status": "blocked", "content": "学校要求补件", "problems": "缺签章",
                    "next_step": "补签", "next_due_on": "2026-10-26", "client_id": str(uuid4()),
                    "expected_progress": before["progress_revision"]}
        assert client.post(timeline, params=params, headers=admin, json=feedback).status_code == 409
        feedback["expected_progress"] = history["progress_revision"]
        data(client.post(timeline, params=params, headers=admin, json=feedback))
        retried = data(client.post(timeline, params=params, headers=admin, json=feedback))
        assert len(retried["items"]) == 1 and len(retried["legacy"]) == 1
        latest = data(client.get(endpoint + "/execution", headers=admin))
        assert latest["latest"]["content"] == feedback["content"] and latest["has_problem"]
        assert latest["latest"]["expected_on"] == body["expected_on"]
        assert latest["latest"]["next_due_on"] == feedback["next_due_on"]
        assert client.post(endpoint + "/execution", headers=admin, json={
            **body, "expected_progress_id": saved["latest_progress_id"],
        }).status_code == 409
        for url in (f"{BASE}/collections", f"{BASE}/collections/periods/2026-10", SPORADIC):
            row = next(r for r in data(client.get(url, headers=admin))["items"]
                       if r["sheet_id"] == "sales-sheet" and r["row"] == 3)
            assert row["latest_feedback"]["content"] == feedback["content"]
        report = data(client.post(f"{BASE}/collections/summary-report", json={"scope": "problems"}, headers=admin))
        assert report["items"][0]["content"] == feedback["content"]
        assert "企微零星回款共 5 笔" in data(client.post("/api/v1/collections/summary", headers=admin))["text"]
        assert data(client.get(SPORADIC, headers=admin))["amount"] == listed["amount"]
        changed = deepcopy(book.sheets)
        changed[0]["rows"][2]["cells"][13] = None
        book.sheets, book.revision = changed, "2"
        db.commit()
        hidden = data(client.get(endpoint + "/execution", headers=admin))
        assert hidden["latest"]["content"] == body["content"] and hidden["latest_shared_id"] is None
        assert client.get(timeline, params={**params, "revision": "2"}, headers=admin).status_code == 404
    finally:
        db.execute(delete(WorkbookCollectionProgress).where(WorkbookCollectionProgress.request_id.in_(
            select(WorkbookCollectionRequest.id).where(WorkbookCollectionRequest.workbook_id == book.id))))
        db.execute(delete(WorkbookCollectionRequest).where(WorkbookCollectionRequest.workbook_id == book.id))
        db.commit()
