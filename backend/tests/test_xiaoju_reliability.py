"""隔离库验证中断重试、候选选择、并发和跨步骤确认。"""
from concurrent.futures import ThreadPoolExecutor
import uuid

import pytest

from app.core.config import settings
from app.core.response import BizError
from app.services import xiaoju_sessions as sessions, xiaoju_service as service
from app.services.xiaoju_tools import XiaoJuTools
from tests.conftest import data
from tests.test_operations import project, task, uid, BASE

API = "/api/v1/assistant"


@pytest.fixture
def idle(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "data/files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: calls.append(args))
    return calls


def test_network_retry_is_exactly_once(idle, db, login, client):
    owner = uid(db, "admin")
    key = uuid.uuid4().hex
    def send(_):
        return service.create("处理我的工作", [], owner, request_id=key)
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(send, range(3)))
    assert len(idle) == 1 and len({t["id"] for t in results}) == 1
    session = sessions.load(owner, results[0]["session_id"])
    assert len(session["messages"]) == 1
    assert client.post(API + "/tasks", headers=login("admin"), json={"request_id": key, "message": "不同问题"}).status_code == 409
    other = data(client.post(API + "/tasks", headers=login("xiekai"), json={"request_id": key, "message": "处理我的工作"}))
    assert other["session_id"] != session["id"]


def test_two_questions_on_same_session_cannot_race(idle, db):
    owner = uid(db, "admin")
    session = sessions.create(owner)
    def send(i):
        try:
            return service.create(f"并发消息 {i}", [], owner, session_id=session["id"])["state"]
        except BizError as exc:
            return exc.http_status
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(send, range(3)))
    assert len(idle) == 1 and results.count("queued") == 1 and results.count(409) == 2


def test_choose_then_edit_confirm_and_resume_without_browser(idle, client, db, login, project):
    item = task(client, login, db, project, title="移动欠费催收", due_date="2026-11-02")
    owner = uid(db, "xiekai")
    auth = login("xiekai")
    other = data(client.post(f"{BASE}/{project['id']}/tasks", headers=login("wujun"), json={
        "title": item["title"], "owner_id": owner, "due_date": "2026-10-31"}))
    initial = service.create("填写反馈，确认后生成纪要", [], owner)
    tid, sid = initial["id"], initial["session_id"]
    tools = XiaoJuTools(owner, task_id=tid, workflow_id=tid)
    found = tools.execute("prepare_task_feedback", {"task_title": "移动催费", "project_name": project["name"],
                                                   "content": "进度初稿", "next_action": "生成反馈纪要"})
    assert not found["ok"] and len(found["matches"]) == 2
    service._change(service.task_root(), tid, lambda t: t.update(state="waiting_input", selection=tools.selection))
    sessions.finish(owner, sid, tid, "请选择任务")
    assert sessions.list_for_user(owner)[0]["pending"][tid] == "choose"
    choice = API + "/tasks/" + tid + "/choose-feedback"
    assert client.post(choice, headers=login("admin"), json={"task_id": item["id"]}).status_code == 403
    assert client.post(choice, headers=auth, json={"task_id": 99999999}).status_code == 403
    chosen = data(client.post(choice, headers=auth, json={"task_id": item["id"]}))
    assert client.post(choice, headers=auth, json={"task_id": other["id"]}).status_code == 409
    assert chosen["state"] == "awaiting_confirmation" and not chosen.get("selection")
    assert sessions.list_for_user(owner)[0]["pending"][tid] == "confirm"
    card, = chosen["business_actions"]
    assert card["request"]["path"]["task_id"] == item["id"]
    path = API + "/business/actions/" + card["id"]
    data(client.patch(path, headers=auth, json={"version": 0, "changes": {"content": "人工修改后的反馈"}}))
    req = {"approve": True, "version": 1, "continue_workflow": True}
    response = data(client.post(path + "/confirm", headers=auth, json=req))
    following = response["next_task"]
    assert following["workflow_id"] == tid and following["session_id"] == sid and len(idle) == 2
    assert response["action"]["verified"]["反馈内容"] == "人工修改后的反馈"
    assert "pending" not in sessions.list_for_user(owner)[0]
    retry = data(client.post(path + "/confirm", headers=auth, json=req))
    assert retry["reused"] and retry["next_task"]["id"] == following["id"] and len(idle) == 2
    assert sessions.load(owner, sid)["last_task_id"] == following["id"]
    assert data(client.get(f"{BASE}/tasks/{other['id']}", headers=auth))["revision"] == other["revision"]
    assert data(client.get(f"{BASE}/tasks/{item['id']}", headers=auth))["revision"] == item["revision"] + 1


def test_invalid_amounts_do_not_make_misleading_tables(db):
    tools = XiaoJuTools(uid(db, "admin"))
    columns = [{"key": "amount", "title": "金额"}]
    def table(value, cols=columns):
        return tools.render_table_artifact("金额", cols, [{"amount": value}])
    assert not table(1, columns * 2)["ok"]
    assert not table(float("inf"))["ok"] and not table(float("nan"))["ok"]
    assert not tools.render_table_artifact("金额", columns, [{"value": 24}])["ok"]
    assert table(9007199254740993)["ok"] and tools.artifacts[-1]["rows"][0]["amount"] == "9007199254740993"
    assert table(0.004)["ok"] and tools.artifacts[-1]["rows"][0]["amount"] == 0.004
    assert not tools.render_chart_artifact("超出精度", "bar", ["A"], [{"data": [9007199254740993]}])["ok"]


def test_polling_does_not_overwrite_just_finished_task(idle, db, monkeypatch):
    owner = uid(db, "admin")
    task = service.create("生成今天的日报", [], owner)
    root = service.task_root()
    service._change(root, task["id"], lambda t: t.update(state="running"))

    def released(_):
        service._change(root, task["id"], lambda t: t.update(state="succeeded", message="报表已生成"))
        return True

    monkeypatch.setattr(service, "_released", released)
    result = service.read(task["id"], owner)
    assert result["state"] == "succeeded" and result["message"] == "报表已生成"
    assert service._load(root, task["id"])["state"] == "succeeded"


def test_archived_or_hidden_task_cannot_be_reopened_through_transcript(idle, client, login, project, db):
    from tests.test_operations import member
    item = task(client, login, db, project, title="团队任务")
    member(client, login, db, project, "yangyue")
    user_id = uid(db, "yangyue")
    active = service.create("为团队任务写反馈", [], user_id)
    tid, sid = active["id"], active["session_id"]
    tools = XiaoJuTools(user_id, task_id=tid, workflow_id=tid)
    card = tools.prepare_task_feedback(project["name"], item["title"], "团队内容")["action"]
    service._change(service.task_root(), tid, lambda t: t.update(state="awaiting_confirmation", business_actions=[card]))
    sessions.finish(user_id, sid, tid, "任务详情")
    branch = sessions.fork(user_id, sid)
    assert all("task_id" not in m for m in branch["messages"])
    data(client.put(f"{BASE}/tasks/{item['id']}", headers=login("wujun"), json={"visibility": "selected", "viewer_ids": []}))
    for ident in [sid, branch["id"]]:
        r = client.get(API + "/sessions/" + ident, headers=login("yangyue"))
        assert r.status_code == 403 and "任务详情" not in r.text


def test_cancel_is_idempotent_and_steering_stops(idle, client, login):
    headers = login("admin")
    initial = data(client.post(API + "/tasks", headers=headers, json={"message": "起草报告"}))
    url = API + "/tasks/" + initial["id"]
    for _ in range(2):
        assert data(client.post(url + "/cancel", headers=headers))["state"] == "cancelled"
    assert client.post(url + "/steer", headers=headers, json={"message": "补充一句"}).status_code == 400
    messages = data(client.get(API + "/sessions/" + initial["session_id"], headers=headers))["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]


@pytest.mark.parametrize("body,ok", [
    ({"content": [{"type": "text", "text": "OK"}]}, True),
    ({"choices": [{"message": {"content": "OK"}}]}, True),
    ({"content": [{"type": "text", "text": "  "}]}, False),
    ({"content": [{"type": "thinking"}]}, False),
    ({"error": {"message": "provider refused"}, "content": "error"}, False),
    ({}, False),
])
def test_ping_requires_actual_reply(monkeypatch, body, ok):
    import httpx
    monkeypatch.setattr(settings, "llm_model", "review-test")
    monkeypatch.setattr(settings, "assistant_models", "review-test")
    monkeypatch.setattr(settings, "llm_base_url", "http://127.0.0.1:1/v1")
    monkeypatch.setattr(settings, "llm_api_key", "local-example")
    monkeypatch.setattr(httpx.Client, "post", lambda *a, **kw: httpx.Response(200, json=body))
    assert service.ping_model()["reachable"] is ok
