"""编辑、补正、重入和确认必须走真实业务接口，不在测试中模拟写入。"""
import uuid

import pytest

from app.core.config import settings
from app.core.response import BizError
from app.services import xiaoju_business as business, xiaoju_business_state as state
from app.services.xiaoju_tools import XiaoJuTools
from tests.conftest import data
from tests.test_operations import BASE, project, task, uid

CARDS = "/api/v1/assistant/business/actions/"


@pytest.fixture
def work(client, login, db, project, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    item = task(client, login, db, project, title="移动欠费催收落地", due_date="2026-10-15")
    return project, item, uid(db, "xiekai"), login("xiekai")


@pytest.mark.parametrize("mcp", [False, True])
def test_edit_confirmation_writes_exactly_once(work, client, login, mcp):
    prj, item, owner, headers = work
    path = f"{BASE}/tasks/{item['id']}"
    tools = XiaoJuTools(owner, intent="写一个反馈")
    if mcp:
        pending = tools.execute("execute_business_operation", {"operation_id": "mcp.ops.task_feedback",
            "request": {"body": {"task_id": item["id"], "content": "测试", "status": "doing"}}})
    else:
        pending = tools.execute("prepare_task_feedback", {"project_name": prj["name"], "task_title": "移动催费",
                                                        "content": "测试", "next_action": "根据结果准备周报"})
    assert pending["requires_confirmation"], pending
    card = pending["action"]
    assert card["targets"]["逾期"] and card["targets"]["任务"] == item["title"]
    assert card["request"]["body"]["expected_revision"] == item["revision"]
    assert card["continue_workflow"] == (not mcp)
    url = CARDS + card["id"]
    assert client.post(url + "/confirm", headers=headers, json={"approve": True}).status_code == 400
    assert data(client.get(url, headers=headers))["state"] == "pending"
    for key in ("task_id", "expected_revision", "owner_id", "approved", "files"):
        assert client.patch(url, headers=headers, json={"version": 0, "changes": {key: 12}}).status_code == 403
    edits = {"content": "人工核对过的反馈", "status": "doing", "incomplete_reason": "等回单", "progress": 38, "next_step": "明天联系"}
    patch = {"changes": edits, "version": 0}
    assert client.patch(url, headers=login("admin"), json=patch).status_code == 403
    revised = data(client.patch(url, headers=headers, json=patch))
    assert revised["version"] == 1 and revised["request"]["body"]["content"] == edits["content"]
    assert client.patch(url, headers=headers, json=patch).status_code == 409
    assert client.post(url + "/confirm", headers=headers, json={"approve": True, "version": 0}).status_code == 409
    assert data(client.get(path, headers=headers))["revision"] == item["revision"]
    result = data(client.post(url + "/confirm", headers=headers, json={"approve": True, "version": 1}))
    assert result["result"]["ok"] and result["action"]["state"] == "executed"
    saved = data(client.get(path, headers=headers))
    assert saved["revision"] == item["revision"] + 1 and saved["progress"] == 38
    assert saved["next_step"] == edits["next_step"] and saved["updates"][0]["content"].startswith(edits["content"])
    assert result["action"]["verified"]["反馈编号"] == saved["updates"][0]["id"]
    assert result["action"]["page"] == f"/operations/{prj['id']}?task={item['id']}"
    assert data(client.post(url + "/confirm", headers=headers, json={"approve": True, "version": 1}))["reused"]
    assert data(client.get(path, headers=headers))["revision"] == saved["revision"]
    assert client.patch(url, headers=headers, json={"version": 1, "reopen": True}).status_code == 409


def test_previously_failed_feedback_can_reopen_without_submitting(work, client):
    _, item, owner, headers = work
    request = {"body": {"task_id": item["id"], "content": "测试", "status": "doing"}}
    card = business.BusinessExecutor(owner).execute("mcp.ops.task_feedback", request)["action"]
    old = state.read("actions", card["id"], owner)
    old.update(state="failed", targets=None, error="执行失败：受阻或逾期任务请填写未完成原因")
    old.pop("fields")
    old.pop("version")
    old["request"]["body"].pop("expected_revision")
    state.write("actions", old)
    url = CARDS + old["id"]
    assert data(client.get(url, headers=headers))["can_reopen"]
    revised = data(client.patch(url, headers=headers, json={"reopen": True, "version": 0}))
    assert revised["state"] == "pending" and revised["fields"] and revised["targets"]["任务"] == item["title"]
    assert revised["request"]["body"]["content"] == "测试"
    assert data(client.get(f"{BASE}/tasks/{item['id']}", headers=headers))["revision"] == item["revision"]
    data(client.post(url + "/confirm", headers=headers, json={"approve": False, "version": 1}))
    assert client.patch(url, headers=headers, json={"reopen": True, "version": 1}).status_code == 409


def test_feedback_preserves_existing_plan_and_blocks_stale_drafts(client, work):
    prj, item, owner, headers = work
    url = f"{BASE}/tasks/{item['id']}/feedback"
    data(client.post(url, headers=headers, json={"status": "doing", "progress": 30, "next_step": "明天核对",
                                                "content": "已联系", "incomplete_reason": "等待回单"}))
    args = {"project_name": prj["name"], "task_title": "移动催费", "content": "今天再次联系"}
    card = XiaoJuTools(owner).execute("prepare_task_feedback", args)["action"]
    assert card["request"]["body"]["next_step"] == "明天核对"
    assert card["request"]["body"]["incomplete_reason"] == "等待回单"
    data(client.post(url, headers=headers, json={"status": "doing", "progress": 45, "content": "其他更新", "incomplete_reason": "复核中"}))
    with pytest.raises(BizError, match="已变化"):
        business.confirm(card["id"], owner)
    assert business.read_action(card["id"], owner)["state"] == "stale"
    updated = business.revise(card["id"], owner, 0, {}, reopen=True)
    assert updated["targets"]["当前进度"] == 45
    assert updated["request"]["body"]["incomplete_reason"] == "复核中"


def test_same_name_task_needs_disambiguation(client, login, work):
    prj, item, owner, headers = work
    data(client.post(f"{BASE}/{prj['id']}/tasks", headers=login("wujun"), json={
        "owner_id": owner, "title": item["title"], "due_date": "2026-10-30"}))
    args = {"project_name": prj["name"], "task_title": "移动催费", "content": "收到"}
    result = XiaoJuTools(owner).execute("prepare_task_feedback", args)
    assert not result["ok"] and len(result["matches"]) == 2 and not state.list_actions(owner)


def test_ticket_and_project_plan_edits_are_pending_until_confirmed(client, login, db, work):
    prj, item, _, _ = work
    owner = uid(db, "admin")
    tools = XiaoJuTools(owner, intent="登记工单")
    marker = uuid.uuid4().hex[:8]
    result = tools.execute_business_operation("service.register", {"body": {"customer_name": marker, "problem_desc": "设备显示异常"}})
    assert result["requires_confirmation"] and not tools.business.results
    draft = business.revise(result["action"]["id"], owner, 0, {"problem_desc": "会议室屏幕无法开机"})
    assert draft["state"] == "pending"
    final = business.confirm(draft["id"], owner, version=1)
    assert final["result"]["ok"]
    tickets = data(client.get("/api/v1/service/tickets", params={"keyword": marker}, headers=login("admin")))
    tid = tickets["items"][0]["id"]
    change = XiaoJuTools(owner, intent="修改工单状态").execute_business_operation("service.set_status",
        {"path": {"ticket_id": tid}, "body": {"status": 3}})["action"]
    with pytest.raises(BizError, match="根因"):
        business.confirm(change["id"], owner)
    revised = business.revise(change["id"], owner, 0, {"status": 2, "root_cause": "现场排查"})
    business.confirm(change["id"], owner, version=revised["version"])
    assert data(client.get(f"/api/v1/service/tickets/{tid}", headers=login("admin")))["status"] == 2
    runner = business.BusinessExecutor(owner, intent="填写季度计划")
    draft = runner.execute("operations.record_project_progress_entries", {"path": {"project_id": prj["id"]},
        "body": {"entries": [{"progress": "已沟通", "next_plan": "回访", "next_due_date": "2026-10-25"}]}})["action"]
    revised = business.revise(draft["id"], owner, 0, {"entries.0.next_plan": "现场回访", "entries.0.next_due_date": "2026-10-27"})
    assert revised["targets"]["新增负责人计划"] == 1
    receipt = business.confirm(draft["id"], owner, version=1)["result"]
    tid, = receipt["data"]["created_task_ids"]
    actual = data(client.get(f"{BASE}/tasks/{tid}", headers=login("wujun")))
    assert actual["title"] == "现场回访" and actual["owner_id"] == prj["owner_id"]
