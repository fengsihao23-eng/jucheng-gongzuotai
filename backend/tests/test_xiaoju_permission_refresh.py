"""同账号切换角色、项目和单条任务可见范围，历史消息与新会话应一致。"""
import pytest
from sqlalchemy import select

from app.api.auth import profile, visible_menus
from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import BizError
from app.models import McpTool, OpsMember, OpsProject, SysUser
from app.services import xiaoju_access, xiaoju_business as business, xiaoju_service as service, xiaoju_sessions as sessions
from app.services.xiaoju_tools import XiaoJuTools, visible_tools
from tests.conftest import data
from tests.test_operations import BASE, member, project, task, uid

API = "/api/v1/assistant"


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)


@pytest.mark.parametrize("name", ["chenjing", "wujun", "zengli", "admin"])
def test_account_answer_matches_workspace_and_model(client, login, db, name, offline):
    headers = login(name)
    me = data(client.get("/api/v1/auth/me", headers=headers))
    info = data(client.get(API + "/catalog", headers=headers))
    access = info["access"]
    assert access["roles"] == [r["name"] for r in me["roles"]]
    keys = set(me["menus"])
    for flag, key in (("key_project_team", "market"), ("general_project_team", "general_projects"),
                      ("ledger_project_team", "projects")):
        if me[flag]:
            keys.add(key)
    assert {page["key"] for page in access["pages"]} == keys
    p = build_principal(db.get(SysUser, me["id"]))
    tools = {t["name"] for t in visible_tools(p, access)}
    assert ("prepare_task_feedback" in tools) == ("operations.operation_feedback" in info["business_operations"])
    assert ("discover_credentials" in tools) == me["is_admin"]
    question = "我当前账号有哪些权限？"
    answer = data(client.post(API + "/chat", headers=headers, json={"message": question}))["message"]
    assert all(role in answer and role in xiaoju_access.prompt(access) for role in access["roles"])
    assert access["scope_label"] in answer and access["project_scope"] in answer
    started = service.create(question, [], me["id"])
    service._run(service.task_root(), started["id"], question, [], me["id"])
    result = service.read(started["id"], me["id"])
    assert result["state"] == "succeeded" and result["message"] == answer
    assert not result["business_actions"]


def test_project_creation_and_team_revisions_do_not_depend_on_menu_changes(db):
    user = SysUser(wecom_userid="xj-scope-test", name="项目团队权限复测", workbench_enabled=True)
    db.add(user)
    db.flush()
    p = build_principal(user)
    assert "operations" not in visible_menus(db, p)
    assert not xiaoju_access.match_pages(xiaoju_access.pages(db, p), "打开运营项目")
    p.buttons.add("operations:manage")
    assert "operations" in visible_menus(db, p)
    assert xiaoju_access.match_pages(xiaoju_access.pages(db, p), "打开运营项目")[0]["path"] == "/operations"
    p.buttons.discard("operations:manage")
    projects = [OpsProject(name=f"权限刷新-{i}", owner_id=uid(db, "admin")) for i in range(2)]
    db.add_all(projects)
    db.flush()
    db.add(OpsMember(project_id=projects[0].id, user_id=user.id, role="member"))
    db.flush()
    first = profile(p, db)
    second = OpsMember(project_id=projects[1].id, user_id=user.id, role="viewer")
    db.add(second)
    db.flush()
    joined = profile(p, db)
    second.role = "manager"
    db.flush()
    managed = profile(p, db)
    assert first["menus"] == joined["menus"] == managed["menus"]
    assert len({x["permission_revision"] for x in [first, joined, managed]}) == 3


def test_change_tool_grants_rechecks_sessions_and_forks(db, offline):
    user = uid(db, "admin")
    session = sessions.create(user)
    row = db.scalar(select(McpTool).where(McpTool.enabled.is_(True)))
    try:
        row.enabled = False
        db.commit()
        for method in (sessions.load, sessions.fork):
            with pytest.raises(BizError, match="权限"):
                method(user, session["id"])
        assert not sessions.list_for_user(user)
    finally:
        row.enabled = True
        db.commit()
    assert sessions.load(user, session["id"])["id"] == session["id"]


@pytest.mark.parametrize("source", ["card", "query", "choice"])
def test_losing_one_task_hides_title_transcript_and_drafts(offline, project, client, db, login, source):
    item = task(client, login, db, project, title="仅测试任务可见性")
    member(client, login, db, project, "yangyue")
    user = uid(db, "yangyue")
    active = service.create("受限的任务摘要", [], user)
    tid, sid = active["id"], active["session_id"]
    if source == "card":
        card = XiaoJuTools(user, task_id=tid, workflow_id=tid).prepare_task_feedback(
            project["name"], item["title"], "只准备草稿")["action"]
        fields = {"business_actions": [card], "state": "awaiting_confirmation"}
    elif source == "query":
        receipt = business.BusinessExecutor(user, task_id=tid).execute(
            "operations.operation_tasks", {"query": {"project_id": project["id"]}})
        fields = {"business_results": [receipt], "state": "succeeded"}
    else:
        fields = {"selection": {"matches": [item]}, "state": "waiting_input"}
    service._change(service.task_root(), tid, lambda t: t.update(**fields))
    sessions.finish(user, sid, tid, "团队记录")
    fork = sessions.fork(user, sid)
    auth = login("yangyue")
    base = API + "/sessions"
    assert len(data(client.get(base, headers=auth, params={"active": sid}))) == 2
    data(client.put(f"{BASE}/tasks/{item['id']}", headers=login("wujun"), json={"visibility": "selected", "viewer_ids": []}))
    assert data(client.get(base, headers=auth)) == []
    for path in ("?active=" + sid, "/" + sid, "/" + fork["id"]):
        response = client.get(base + path, headers=auth)
        assert response.status_code == 403 and "团队记录" not in response.text and "受限的任务摘要" not in response.text
    if source == "card":
        with pytest.raises(BizError):
            business.confirm(card["id"], user)
        assert "只准备草稿" not in client.get(f"{BASE}/tasks/{item['id']}", headers=login("wujun")).text


def test_general_project_snapshot_keeps_workspace(monkeypatch, db):
    called = []
    def read(target, request, user_id):
        called.append((target.id, request["query"]))
        return {"project_code": "P"}, "ok"
    monkeypatch.setattr(business, "invoke", read)
    operation = business.catalog.operations()["market.edit_key_project"]
    before = business._snapshot(operation, {"path": {"project_code": "P"}, "query": {"scope": "general"}},
                                uid(db, "admin"))
    assert called == [("market.key_project_detail", {"scope": "general"})]
    assert before["query"] == {"scope": "general"}


def test_starter_can_receive_only_assistant_without_extra_menus(client, db, login, offline):
    from app.core.permissions import STARTER_ROLE
    from tests.test_business_owner_access import make_user
    user, headers = make_user(db, "独立入口验收", role=STARTER_ROLE, menus=["operations"])
    path = f"/api/v1/admin/users/{user.id}"
    admin = login("admin")
    original = data(client.get(path + "/effective-permissions", headers=admin))
    initial = data(client.get("/api/v1/auth/me", headers=headers))
    assert not initial["xiaoju_enabled"] and client.get(API + "/catalog", headers=headers).status_code == 403

    def save(before, menus):
        return data(client.put(path + "/permissions", headers=admin, json={
            "role_codes": [STARTER_ROLE], "expected_revision": before["permission_revision"],
            "permissions": {**original["individual_permissions"], "menus": menus}}))

    changed = save(original, ["operations", "xiaoju"])
    me = data(client.get("/api/v1/auth/me", headers=headers))
    assert changed["xiaoju_enabled"] and me["xiaoju_enabled"]
    assert set(me["menus"]) == set(initial["menus"]) | {"xiaoju"}
    for key in ("buttons", "roles", "data_scope", "sections", "all_project_access", "all_business_access"):
        assert initial[key] == me[key]
    info = data(client.get(API + "/catalog", headers=headers))
    assert not any(r["key"] == "workbuddy" for r in info["connectors"])
    assert "operations.operation_feedback" not in info["business_operations"]
    assert client.get("/api/v1/portal/cards", headers=headers).status_code == 403
    assert not XiaoJuTools(user.id).execute("prepare_personal_workbuddy", {})["ok"]
    session = data(client.post(API + "/sessions", headers=headers, json={}))
    assert not save(changed, ["operations"])["xiaoju_enabled"]
    assert client.get(API + "/sessions/" + session["id"], headers=headers).status_code == 403
    with pytest.raises(BizError):
        sessions.load(user.id, session["id"])


def test_account_default_all_does_not_imply_unrestricted_collection_scope(offline, db, client):
    from tests.test_business_owner_access import make_user
    user, headers = make_user(db, "市场经理权限复测", role="SC-01", menus=["market", "operations", "collections"])
    user.all_project_access = True
    db.commit()
    for question in ["我能看到什么权限", "我有什么权限", "我当前账号有哪些权限？"]:
        reply = data(client.post(API + "/chat", headers=headers, json={"message": question}))["message"]
        assert "全部项目" in reply and "全公司" in reply and "仅本人负责的记录" in reply
        assert "经营业绩" not in reply and "项目台账" not in reply
    assert not xiaoju_access.account_question("帮我查同事有什么权限，顺便修改我的菜单")


def test_empty_accessible_collection_does_not_mean_zero_company_receipts(offline, db, client, monkeypatch):
    from tests.test_business_owner_access import make_user
    user, headers = make_user(db, "受限回款验收", menus=["collections"])
    calls = []
    def invoke(op, request, user_id, **kwargs):
        assert op.id == "collections.collection_board" and user_id == user.id
        calls.append(op.id)
        return {"source_mode": "workbook", "source": {"synced_at": "2026-10-20T00:30:00+00:00", "stale": False},
                "access_scope": "owner", "overall_summary": {"count": 0},
                "month_received": {"period": "2026-10", "available": False, "amount": None},
                "collection_cards": [{"period": "2026-10", "amount": "0.00", "available": True}]}, "ok"
    monkeypatch.setattr(business, "invoke", invoke)
    q = "本月的回款情况，给我看看"
    started = service.create(q, [], user.id)
    service._run(service.task_root(), started["id"], q, [], user.id)
    result = data(client.get(API + "/tasks/" + started["id"], headers=headers))
    assert calls == ["collections.collection_board"] and not result["business_actions"]
    assert result["business_results"][0]["operation_id"] == calls[0]
    assert "由你负责" in result["message"] and "无法据此判断全公司" in result["message"]
    assert "0.00" not in result["message"] and "2026-10-20 08:30" in result["message"]
    assert not xiaoju_access.monthly_question(q + "并给客户发催款通知")
