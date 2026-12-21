"""跨模块经营检查必须沿用当前业务权限和回执口径，不能触发写入或来源同步。"""
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core.config import settings
from app.core.response import forbidden
from app.services import xiaoju_business as business, xiaoju_management_review as review
from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace
from app.services.xiaoju_tools import XiaoJuTools
from tests.conftest import data
from tests.test_operations import project, task, uid, BASE


REQUEST = ("请帮我完成今天的全面工作检查。检查待办、审批、重点项目、运营任务、合同回款、商机与项目利润，"
           "按风险排序，列出各负责人待办。写入前必须经我核对，生成 Excel 明细、Word 汇报和可视化图表。")


@pytest.fixture
def open_review(monkeypatch, tmp_path, db):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    monkeypatch.setattr(settings, "assistant_workspace_root", tmp_path / "workspace")

    def run(username="admin", message=REQUEST):
        actor = business.principal(uid(db, username))
        sid = sessions.create(actor.id)["id"]
        tools = XiaoJuTools(actor.id, intent=message, session_id=sid)
        answer = review.answer(message, [], actor, tools)
        return answer, tools
    return run


@pytest.mark.parametrize("message", [
    "检查回款，制作 Excel。", "给我安排任务，审批、待办、商机都要看。",
    "上月经营情况做一次全面工作检查，列出审批、待办、回款。",
    "帮我检查市场工作和利润，没问题再给负责人发通知。",
])
def test_review_does_not_capture_unrelated_requests(message):
    assert review.answer(message, [], None, None) is None


def test_review_matches_actual_pages_and_has_no_side_effects(client, login, db, project, open_review):
    item = task(client, login, db, project, title="待核验的月度节点", due_date="2026-10-08")
    auth = login("admin")
    plan = data(client.get(BASE + "/monthly?month=2026-10", headers=auth))
    key = data(client.get("/api/v1/market/board?scope=key", headers=auth))
    text, tools = open_review()
    assert "只读" in text and not tools.business.actions
    assert all(not r["changed"] and r["ok"] for r in tools.business.results)
    calls = {r["operation_id"] for r in tools.business.results}
    assert {"operations.monthly_plan", "market.board", "collections.collection_board", "notify.my_approvals"} <= calls
    assert "business_workbook.synchronize" not in calls
    summary = {r["area"]: r for r in tools.artifacts[0]["rows"]}
    assert f"生效 {plan['stats']['total']} 项" in summary["运营任务"]["outcome"]
    assert f"预警 {key['summary']['alert_count']} 项" in summary["重点项目"]["outcome"]
    assert "工作台记录" in summary["重点项目"]["source"]
    assert "工作台记录" in summary["站内通知"]["source"]
    assert "未绑定" in summary["企业微信待办"]["outcome"]
    chart = next(a for a in tools.artifacts if a["type"] == "chart")
    assert sum(chart["series"][0]["data"]) == plan["stats"]["total"]
    assert data(client.get(f"{BASE}/tasks/{item['id']}", headers=auth))["revision"] == item["revision"]

    files = {name.rsplit(".", 1)[1]: workspace.read_file(tools.user_id, tools.session_id, name)[0] for name in tools.documents}
    assert set(files) == {"xlsx", "docx"}
    book = load_workbook(BytesIO(files["xlsx"]), data_only=True)
    rows = list(next(sheet for sheet in book if "待办明细" in sheet.title).values)
    assert any(item["title"] in str(row) and item["owner_name"] in str(row) for row in rows)
    with ZipFile(BytesIO(files["docx"])) as archive:
        assert any("charts/chart" in name for name in archive.namelist())
        assert "经营检查结果" in archive.read("word/document.xml").decode()


def test_review_keeps_owner_scope_and_refuses_source_repair(open_review, monkeypatch):
    calls = []
    def run(self, operation_id, request):
        calls.append(operation_id)
        if operation_id == "collections.collection_board":
            result = {"overall_summary": {"count": 0}, "source": {"synced_at": "2026-10-20T00:30:00Z"},
                      "source_mode": "workbook", "total": 0, "items": []}
        elif operation_id == "business_workbook.page":
            result = {"active": True, "source": {"stale": True}, "total": 0, "items": []}
        else:
            raise forbidden()
        return {"ok": True, "data": result, "data_mode": "live"}
    monkeypatch.setattr(business.BusinessExecutor, "execute", run)
    text, tools = open_review("zengli", REQUEST + "请在我确认后再生成文件。")
    summary = {r["area"]: r for r in tools.artifacts[0]["rows"]}
    assert "本人名下无匹配记录" in summary["合同回款"]["outcome"]
    assert "无法推断公司商机" in summary["商机"]["outcome"]
    assert "未获授权" in summary["项目利润"]["outcome"]
    assert "10-20 08:30" in summary["合同回款"]["source"]
    assert "可能已过期" in summary["商机"]["source"]
    assert "0.00" not in str(summary) and "待你确认后" in text
    assert not tools.documents and "business_workbook.synchronize" not in calls


def test_review_uses_full_receipt_for_owner_assignments(open_review, monkeypatch):
    rows = [{"title": f"测试 {n}", "owner_id": 1, "owner_name": f"同事 {n}",
             "approval_status": "approved", "status": "doing", "project_name": "履约项目",
             "due_date": "2026-10-01", "overdue": n == 13, "needs_update": False, "carryover": False}
            for n in range(14)]
    result = {"items": rows, "stats": {"total": 14, "done": 0, "pending": 14, "overdue": 1,
                                      "on_time": 0, "late_done": 0, "unknown_done": 0}, "review_inbox": []}

    def run(self, operation_id, request):
        if operation_id != "operations.monthly_plan":
            raise forbidden()
        return {"ok": True, "data": business.compact(result), "result_id": "receipt", "data_truncated": True}

    def full_read(receipt, user_id, *, full=False):
        assert full and receipt == "receipt"
        return {"ok": True, "data": result, "data_mode": "local"}

    monkeypatch.setattr(business.BusinessExecutor, "execute", run)
    monkeypatch.setattr(business, "read_result", full_read)
    text, tools = open_review()
    assert "测试 13" in text
    assert tools.artifacts[-1]["rows"][0]["owner"] == "同事 13"
    content = workspace.read_file(tools.user_id, tools.session_id, next(x for x in tools.documents if x.endswith(".xlsx")))[0]
    book = load_workbook(BytesIO(content))
    assert next(sheet for sheet in book if "待办明细" in sheet.title).max_row == 15


def test_mixed_sources_are_labelled_separately(open_review, monkeypatch):
    def run(self, operation_id, request):
        if operation_id == "notify.my_approvals":
            data = {"items": [{"type": "费用", "status": "审批中", "received_via": "callback"},
                              {"type": "合同", "status": "已通过", "received_via": "mock"}]}
        elif operation_id == "notify.my_notifications":
            data = {"unread": 15}
        elif operation_id == "wecom_personal.sync_status":
            data = {"bound": False}
        else:
            raise forbidden()
        return {"ok": True, "data": data, "data_mode": "local"}

    monkeypatch.setattr(business.BusinessExecutor, "execute", run)
    text, tools = open_review("zengli", REQUEST.replace("Excel 明细、Word 汇报和", ""))
    assert "未绑定" in text and "项目利润未获授权" in text
    summary = {r["area"]: r for r in tools.artifacts[0]["rows"]}
    assert "未读 15 条" in summary["站内通知"]["outcome"]
    assert "工作台记录" in summary["站内通知"]["source"]
    assert "企微回调" in summary["本人提交的审批"]["source"]
    assert "演示录入" in summary["本人提交的审批"]["source"]
    assert "1 单审批中" in summary["本人提交的审批"]["outcome"]
    assert not tools.documents
