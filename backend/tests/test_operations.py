"""运营项目会议需求：跨部门授权、任务反馈闭环、资金口径和 AI 共用入口。"""
import uuid
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.permissions import OPERATIONS_FEEDBACK
from app.core.response import BizError
from app.core.timeutil import TZ
from app.models import OpsTask, SysNotify, SysUser
from tests.conftest import data, deletion_body

BASE = "/api/v1/operations"


def uid(db, name):
    return db.scalar(select(SysUser.id).where(SysUser.wecom_userid == name))


@pytest.fixture
def project(client, login, db):
    result = data(client.post(BASE, headers=login("admin"), json={
        "name": f"智慧校园验收-{uuid.uuid4().hex[:8]}", "owner_id": uid(db, "wujun"),
        "objective": "完成目标学校对接和设备建设", "category": "智慧校园"}))
    # 公司审核人也必须显式加入团队，角色本身不再开放所有项目。
    data(client.post(f"{BASE}/{result['id']}/members", headers=login("admin"),
                     json={"user_id": uid(db, "zhangzhenhua"), "role": "member"}))
    return result


def member(client, login, db, project, name="xiekai", role="member"):
    return data(client.post(f"{BASE}/{project['id']}/members", headers=login("admin"),
                           json={"user_id": uid(db, name), "role": role}))


def task(client, login, db, project, name="xiekai", **kw):
    member(client, login, db, project, name)
    return data(client.post(f"{BASE}/{project['id']}/tasks", headers=login("wujun"), json={
        "title": "完成学校方案确认", "owner_id": uid(db, name), "due_date": "2026-10-25", **kw}))


def report(client, login, task, name="xiekai", **kw):
    return client.post(f"{BASE}/tasks/{task['id']}/feedback", headers=login(name), json={
        "content": "已联系校方，等待方案反馈", "status": "doing", "progress": 40, "next_step": "明天确认方案", "incomplete_reason": "等待校方确认", **kw})


def test_membership_is_independent_of_department_data_scope(client, login, db, project):
    # 财务虽有 all 数据范围，也不能读取未参与的运营项目。
    assert client.get(f"{BASE}/{project['id']}", headers=login("chenjing")).status_code == 404
    assert project["id"] not in [p["id"] for p in data(client.get(BASE, headers=login("chenjing")))["items"]]
    member(client, login, db, project)
    r = data(client.get(f"{BASE}/{project['id']}", headers=login("xiekai")))
    assert r["my_role"] == "member" and not r["can_manage"]
    assert "operations" in data(client.get("/api/v1/auth/me", headers=login("xiekai")))["menus"]


def test_project_progress_keeps_plan_date_history_and_task_state(client, login, db, project):
    item = task(client, login, db, project)
    base = f"{BASE}/{project['id']}"
    payload = {"progress": "已联系校方", "problems": "等清单", "next_plan": "复核设备"}
    assert client.get(base + "/progress", headers=login("chenjing")).status_code == 404
    assert client.post(base + "/progress", headers=login("xiekai"), json=payload | {"next_due_date": "2026-10-22"}).status_code == 403
    assert client.post(base + "/progress", headers=login("wujun"), json=payload).status_code == 400
    first = data(client.post(base + "/progress", headers=login("wujun"), json=payload | {"next_due_date": "2026-10-22"}))
    second = data(client.post(base + "/progress", headers=login("wujun"), json=payload | {
        "progress": "设备清单已收到", "problems": "", "next_due_date": "2026-10-23"}))
    viewer = login("xiekai")
    history = data(client.get(base + "/progress", headers=viewer))["items"]
    assert [record["id"] for record in history] == [second["id"], first["id"]]
    assert history[1]["problems"] == "等清单" and history[1]["next_due_date"] == "2026-10-22"
    result = data(client.get(base, headers=viewer))
    assert result["latest_progress"]["next_due_date"] == "2026-10-23"
    assert (result["tasks"][0]["id"], result["tasks"][0]["status"]) == (item["id"], "todo")
    assert "复核设备（计划完成：2026-10-23）" in data(client.get(base + "/brief", headers=viewer))["text"]


@pytest.mark.parametrize("name, allowed", [("zhangzhenhua", True), ("wujun", True), ("xuhao", False), ("chenjing", False)])
def test_project_creation_authority(client, login, db, name, allowed):
    r = client.post(BASE, headers=login(name), json={"name": "新运营项目", "owner_id": uid(db, name)})
    assert r.status_code == (200 if allowed else 403)


def test_project_creation_and_handover_notify_only_the_current_owner(client, login, db, project, monkeypatch):
    from app.integration.wecom.base import SendResult
    from app.services import notify_service

    link = f"/operations/{project['id']}"
    q = select(SysNotify).where(SysNotify.ref_type == "ops_project", SysNotify.ref_id == str(project["id"]))
    created = db.scalars(q).all()
    assert {(r.user_id, r.channel, r.link) for r in created} == {
        (project["owner_id"], channel, link) for channel in ("inapp", "wecom_app")}
    queued = next(r for r in created if r.channel == "wecom_app")
    assert queued.send_status == 0

    def notices(name):
        payload = data(client.get("/api/v1/notifications", headers=login(name)))
        return [item for item in payload["items"] if item["link"] == link]

    assert len(notices("wujun")) == 1
    assert not notices("admin")
    body = {"name": project["name"], "owner_id": project["owner_id"]}
    data(client.put(f"{BASE}/{project['id']}", headers=login("admin"), json=body))
    assert len(db.scalars(q).all()) == 2
    new_owner = uid(db, "xiekai")
    data(client.put(f"{BASE}/{project['id']}", headers=login("admin"), json=body | {"owner_id": new_owner}))
    assert not notices("wujun") and len(notices("xiekai")) == 1

    delivered = []

    class Provider:
        def send_app_message(self, ids, message):
            delivered.append((ids, message.msg_type, message.url))
            return SendResult(True, "project")

    monkeypatch.setattr(notify_service, "get_wecom", Provider)
    notify_service.deliver_pending(db, [r.id for r in db.scalars(q)])
    assert queued.send_status == 2
    assert len(delivered) == 1 and delivered[0][:2] == (["xiekai"], "textcard") and delivered[0][2].endswith(link)


def test_assign_only_active_executing_members(client, login, db, project):
    body = {"title": "对接", "owner_id": uid(db, "xiekai"), "due_date": "2026-10-25"}
    path = f"{BASE}/{project['id']}/tasks"
    assert client.post(path, headers=login("admin"), json=body).status_code == 400
    member(client, login, db, project, role="viewer")
    assert client.post(path, headers=login("admin"), json=body).status_code == 400
    member(client, login, db, project)
    assert client.post(path, headers=login("xiekai"), json=body).status_code == 403
    assert client.post(path, headers=login("admin"), json=body).status_code == 200


def test_feedback_nodes_completion_history_and_notifications(client, login, db, project):
    t = task(client, login, db, project, nodes=[{"name": "确认需求", "due_date": "2026-10-21"}, {"name": "提交方案", "due_date": "2026-10-25"}])
    assert t["needs_update"] and t["progress"] == 0
    assert report(client, login, t, status="done", progress=100).status_code == 400
    first = data(report(client, login, t, completed_node_ids=[t["nodes"][0]["id"]]))
    assert first["progress"] == 50 and not first["needs_update"]
    assert first["nodes"][0]["completed_at"] and not first["nodes"][1]["completed_at"]
    final = data(report(client, login, t, status="done", progress=100, content="方案已获确认", completed_node_ids=[t["nodes"][1]["id"]]))
    assert final["progress"] == 100 and final["status"] == "done"
    assert len(final["updates"]) == 3 and "确认需求" in final["updates"][1]["content"]
    assert report(client, login, t).status_code == 409
    notices = db.scalars(select(SysNotify).where(SysNotify.ref_type == "ops_task", SysNotify.ref_id == str(t["id"]))).all()
    assert len([n for n in notices if n.channel == "inapp"]) >= 3
    outbound = [n for n in notices if n.channel == "wecom_app"]
    assert len(outbound) == 1 and outbound[0].send_status == 1
    assert outbound[0].user_id == t["owner_id"]
    assert any(n.user_id == uid(db, "xiekai") for n in notices)
    assert any(n.user_id == uid(db, "wujun") for n in notices)


def test_feedback_advances_node_progress_and_reads_existing_completed_nodes(client, login, db, project):
    t = task(client, login, db, project, nodes=[{"name": name, "due_date": "2026-10-25"}
                                              for name in ("确认需求", "核对清单", "提交方案")])
    headers = login("xiekai")
    path = f"{BASE}/tasks/{t['id']}"
    first, second, third = [n["id"] for n in t["nodes"]]

    def submit(content, node_ids, status="doing"):
        return data(client.post(path + "/feedback", headers=headers, json={
            "content": content, "status": status, "completed_node_ids": node_ids}))

    result = submit("需求已确认", [first])
    assert result["progress"] == result["updates"][0]["progress"] == 33
    assert db.get(OpsTask, t["id"]).progress == 33

    # Simulate an old task saved with a completed node but a stale percentage.
    db.get(OpsTask, t["id"]).progress = 0
    db.commit()
    assert data(client.get(path, headers=headers))["progress"] == 33
    assert data(client.get(f"{BASE}/{project['id']}", headers=headers))["tasks"][0]["progress"] == 33
    monthly = data(client.get(f"{BASE}/monthly", headers=headers, params={"project_id": project["id"], "month": "2026-10"}))
    assert monthly["items"][0]["progress"] == 33 and monthly["stats"]["done"] == 0

    assert submit("清单已核对", [second])["progress"] == 67
    result = submit("方案节点已提交，等待确认整体结果", [third])
    assert result["progress"] == 99 and result["status"] == "doing"
    assert submit("方案已确认", [], "done")["progress"] == 100


def test_team_members_can_feedback_and_foreign_nodes_are_rejected(client, login, db, project):
    t = task(client, login, db, project, visibility="team", due_date="2026-10-19")
    assert t["overdue"]
    member(client, login, db, project, "yangyue")
    member(client, login, db, project, "caofang", "viewer")
    other = task(client, login, db, project, nodes=[{"name": "其他任务节点", "due_date": "2026-10-24"}])
    assert report(client, login, t, completed_node_ids=[other["nodes"][0]["id"]]).status_code == 400
    assert data(client.get(f"{BASE}/tasks/{t['id']}", headers=login("xiekai")))["status"] == "todo"
    assert report(client, login, t, content="   ").status_code == 400
    assert report(client, login, t, status="doing", progress=100).status_code == 400

    for name in ("yangyue", "caofang"):
        detail = data(client.get(f"{BASE}/tasks/{t['id']}", headers=login(name)))
        assert detail["can_feedback"] and not detail["can_edit"] and not detail["can_review"]
        updated = data(report(client, login, t, name, expected_revision=detail["revision"]))
        assert updated["owner_id"] == t["owner_id"]
        assert updated["updates"][0]["author_name"] == db.get(SysUser, uid(db, name)).name

    restricted = task(client, login, db, project, visibility="selected", viewer_ids=[uid(db, "xiekai")])
    assert report(client, login, restricted, "yangyue").status_code == 404


def test_personal_feedback_switch_revokes_current_session_without_changing_visibility(client, login, db, project):
    t = task(client, login, db, project)
    member(client, login, db, project, "yangyue")
    user_id = uid(db, "yangyue")
    root = f"/api/v1/admin/users/{user_id}"
    admin, staff = login("admin"), login("yangyue")
    baseline = data(client.get(root + "/effective-permissions", headers=admin))
    permissions = baseline["individual_permissions"] or baseline["inherited_permissions"]
    assert OPERATIONS_FEEDBACK in permissions["buttons"]

    def save(current, grant):
        return data(client.put(root + "/permissions", headers=admin, json={
            "role_codes": baseline["assigned_roles"],
            "expected_revision": current["permission_revision"], "permissions": grant,
        }))

    current = save(baseline, {**permissions, "buttons": [
        key for key in permissions["buttons"] if key != OPERATIONS_FEEDBACK]})
    try:
        detail_path = f"{BASE}/tasks/{t['id']}"
        assert not data(client.get(detail_path, headers=staff))["can_feedback"]
        assert report(client, login, t, "yangyue").status_code == 403
        assert client.post(detail_path + "/draft", headers=staff, json={"text": "进展"}).status_code == 403
    finally:
        save(current, baseline["individual_permissions"])
    assert data(client.get(detail_path, headers=staff))["can_feedback"]


def test_global_project_view_does_not_grant_nonmembers_feedback(client, login, db, project):
    t = task(client, login, db, project)
    person = db.get(SysUser, uid(db, "chenjing"))
    old_access = person.all_project_access
    person.all_project_access = True
    db.commit()
    try:
        detail = data(client.get(f"{BASE}/tasks/{t['id']}", headers=login("chenjing")))
        assert not detail["can_feedback"]
        assert report(client, login, t, "chenjing").status_code == 403
    finally:
        person.all_project_access = old_access
        db.commit()


def test_member_removal_transfer_and_revocation(client, login, db, project):
    t = task(client, login, db, project)
    path = f"{BASE}/{project['id']}/members/{uid(db, 'xiekai')}"
    assert client.request("DELETE", path, headers=login("admin"), json=deletion_body()).status_code == 409
    assert client.post(f"{BASE}/{project['id']}/members", headers=login("admin"), json={"user_id": uid(db, "xiekai"), "role": "viewer"}).status_code == 409
    member(client, login, db, project, "xuhao")
    data(client.put(f"{BASE}/tasks/{t['id']}", headers=login("admin"), json={"owner_id": uid(db, "xuhao")}))
    assert client.request("DELETE", path, headers=login("admin"), json=deletion_body()).status_code == 200
    for endpoint in (f"/{project['id']}", f"/{project['id']}/brief", f"/tasks/{t['id']}"):
        assert client.get(BASE + endpoint, headers=login("xiekai")).status_code == 404
    assert report(client, login, t).status_code == 404
    assert data(report(client, login, t, "xuhao"))["owner_name"]


def test_overdue_nodes_and_todo_summary(client, login, db, project):
    t = task(client, login, db, project, nodes=[{"name": "需要先确认", "due_date": "2026-10-19"}], cadence="node")
    assert t["overdue"] and not t["needs_update"]
    data(report(client, login, t, status="blocked", content="校方联系人暂未回复"))
    r = data(client.get(f"{BASE}/{project['id']}/brief", headers=login("wujun")))
    assert r["project"]["stats"]["blocked"] == 1 and r["project"]["stats"]["overdue"] == 1
    assert "遇到阻碍" in r["text"] and "明天确认方案" in r["text"]


def test_paused_project_prevents_new_execution(client, login, db, project):
    t = task(client, login, db, project)
    data(client.put(f"{BASE}/{project['id']}", headers=login("admin"), json={"name": project["name"], "owner_id": project["owner_id"], "status": "paused"}))
    assert report(client, login, t).status_code == 409
    assert not data(client.get(f"{BASE}/tasks/{t['id']}", headers=login("xiekai")))["can_feedback"]
    assert t["id"] not in [t["id"] for t in data(client.get(BASE, headers=login("wujun")))["todos"]]


def test_school_equipment_totals_and_income_correction(client, login, db, project):
    h = login("admin"); base = f"{BASE}/{project['id']}"
    s = data(client.post(base + "/schools", headers=h, json={"name": "实验学校", "labor_cost": "100.20", "other_cost": "9.99"}))
    p = data(client.post(base + "/products", headers=h, json={"name": "校园终端", "reference_price": "300.00"}))
    data(client.post(base + f"/schools/{s['id']}/equipment", headers=h, json={"product_id": p["id"], "quantity": 3, "unit_price": "20.01"}))
    # 产品参考价变更不得重写已经登记的实际采购投入。
    data(client.put(base + f"/products/{p['id']}", headers=h, json={"name": "校园终端", "reference_price": "999.00"}))
    path = base + f"/schools/{s['id']}/income"
    inc = data(client.post(path, headers=h, json={"income_date": "2026-10-19", "amount": "32.01"}))
    assert client.post(path, headers=h, json={"income_date": "2026-10-19", "amount": "32.01"}).status_code == 409
    data(client.put(path + f"/{inc['id']}", headers=h, json={"income_date": "2026-10-19", "amount": "42.03"}))
    r = data(client.get(base, headers=h))
    assert Decimal(r["financials"]["total_investment"]) == Decimal("170.22")
    assert Decimal(r["financials"]["total_income"]) == Decimal("42.03")
    assert len(r["schools"][0]["incomes"]) == 1
    assert r["financials"]["daily"] == [{"date": "2026-10-19", "amount": "42.03"}]
    assert client.post(path, headers=h, json={"income_date": "2026-10-21", "amount": "0"}).status_code == 400
    assert client.post(path, headers=h, json={"income_date": "2026-10-18", "amount": "-1"}).status_code == 400
    assert client.post(path, headers=h, json={"income_date": "2026-10-18", "amount": "0.001"}).status_code == 400


def test_nested_school_isolation_and_viewer_read_only(client, login, db, project):
    h = login("admin"); base = f"{BASE}/{project['id']}"
    s = data(client.post(base + "/schools", headers=h, json={"name": "本项目学校"}))
    other = data(client.post(BASE, headers=h, json={"name": "另一运营项目", "owner_id": uid(db, "admin")}))
    otherbase = f"{BASE}/{other['id']}"
    assert client.post(otherbase + f"/schools/{s['id']}/income", headers=h, json={"income_date": "2026-10-20", "amount": "5"}).status_code == 404
    member(client, login, db, project, role="viewer")
    assert client.post(base + "/products", headers=login("xiekai"), json={"name": "未授权写入"}).status_code == 403
    assert client.post(base + "/members", headers=login("xiekai"), json={"user_id": uid(db, "caofang"), "role": "manager"}).status_code == 403
    data(client.put(base + f"/schools/{s['id']}", headers=h, json={"name": "本项目学校", "stage": "proposal", "next_action": "下周提交方案"}))
    history = data(client.get(base + f"/schools/{s['id']}/history", headers=login("xiekai")))["items"]
    assert len(history) == 2 and history[0]["before"]["stage"] == "contact" and history[0]["after"]["stage"] == "proposal"
    assert client.get(base + f"/schools/{s['id']}/history", headers=login("caofang")).status_code == 404


def test_cross_project_product_library_requires_access(client, login, db, project):
    h = login("admin")
    p = data(client.post(f"{BASE}/{project['id']}/products", headers=h, json={"name": "共享设备"}))
    member(client, login, db, project)
    assert p["id"] in [x["id"] for x in data(client.get(BASE + "/products", headers=login("xiekai")))["items"]]
    assert p["id"] not in [x["id"] for x in data(client.get(BASE + "/products", headers=login("caofang")))["items"]]


def test_draft_only_changes_text_not_task(client, login, db, project, monkeypatch):
    from app.integration import llm
    t = task(client, login, db, project)
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: "已联系校方，明天确认需求。")
    r = data(client.post(f"{BASE}/tasks/{t['id']}/draft", headers=login("xiekai"), json={"text": "今天联系了 明天确认"}))
    assert r["assisted"] and "明天" in r["text"]
    assert data(client.get(f"{BASE}/tasks/{t['id']}", headers=login("xiekai")))["progress"] == 0
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: None)
    r = data(client.post(f"{BASE}/tasks/{t['id']}/draft", headers=login("xiekai"), json={"text": "保留原始文字"}))
    assert not r["assisted"] and r["text"] == "保留原始文字"


def test_xiaoju_confirmed_task_assignment_and_acl(client, login, db, project, tmp_path, monkeypatch):
    from app.core.config import settings
    from app.services import xiaoju_business as business
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "var/files")
    member(client, login, db, project)
    runner = business.BusinessExecutor(uid(db, "wujun"), intent="给项目成员布置任务")
    discovered = runner.discover("智慧校园重点任务")
    assert any(op["operation_id"] == "operations.create_operation_task" for op in discovered["operations"])
    action = runner.execute("operations.create_operation_task", {"path": {"project_id": project["id"]}, "body": {
        "title": "通过小聚安排学校拜访", "owner_id": uid(db, "xiekai"), "due_date": "2026-10-26"}})["action"]
    assert action["state"] == "pending"
    result = business.confirm(action["id"], runner.user_id)["result"]
    tid = result["data"]["id"]
    assert data(client.get(f"{BASE}/tasks/{tid}", headers=login("xiekai")))["title"] == "通过小聚安排学校拜访"
    unauthorized = business.BusinessExecutor(uid(db, "caofang"), intent="查看项目")
    with pytest.raises(BizError):
        unauthorized.execute("operations.operation_detail", {"path": {"project_id": project["id"]}})


def test_mcp_reuses_feedback_validation_and_visibility(client, login, db, project):
    from app.mcp_server.server import t_ops_feedback, t_ops_status
    t = task(client, login, db, project)
    p = build_principal(db.get(SysUser, uid(db, "xiekai")))
    assert t_ops_status(db, p, task_id=t["id"])["data"]["id"] == t["id"]
    r = t_ops_feedback(db, p, t["id"], "通过 WorkBuddy 反馈", "doing", 30, "继续跟进")
    assert r["data"]["progress"] == 30
    with pytest.raises(BizError):
        t_ops_status(db, build_principal(db.get(SysUser, uid(db, "caofang"))), project_id=project["id"])


def test_overdue_reminder_also_reaches_project_owner(client, login, db, project, monkeypatch):
    from app.jobs import operations

    monkeypatch.setattr(operations, "now", lambda: datetime(2026, 10, 20, 9, tzinfo=TZ))
    t = task(client, login, db, project, due_date="2026-10-19")
    operations.operations_task_reminder(db, {})
    q = select(SysNotify).where(SysNotify.ref_type == "ops_task_reminder", SysNotify.ref_id == f"{t['id']}:2026-10-20:09")
    rows = db.scalars(q).all()
    assert {r.user_id for r in rows} == {uid(db, "xiekai"), project["owner_id"]}
    assert {r.channel for r in rows} == {"inapp", "wecom_app"}
    assert all(r.send_status == 1 for r in rows)


def test_unfinished_tasks_and_nodes_remind_in_both_slots(client, login, db, project, monkeypatch):
    from apscheduler.triggers.cron import CronTrigger
    from app.jobs import operations, registry

    start = datetime(2026, 10, 20, tzinfo=TZ)
    job = registry.JOBS["operations_task_reminder"]
    cron = CronTrigger(timezone=TZ, **job.cron)
    morning = cron.get_next_fire_time(None, start)
    afternoon = cron.get_next_fire_time(morning, morning)
    assert morning == start.replace(hour=9) and afternoon == start.replace(hour=15)
    clock = [morning]
    monkeypatch.setattr(operations, "now", lambda: clock[0])
    t = task(client, login, db, project, cadence="node", nodes=[
        {"name": "确认需求", "due_date": "2026-10-23"}, {"name": "提交方案", "due_date": "2026-10-25"}])
    q = select(SysNotify).where(SysNotify.ref_type == "ops_task_reminder", SysNotify.ref_id.startswith(f"{t['id']}:"))

    assert registry.run_job(job.name).status == "success"
    assert registry.run_job(job.name).status == "skipped"
    assert registry.run_job(job.name, force=True).status == "success"
    rows = db.scalars(q).all()
    assert len(rows) == 2
    assert all(r.user_id == t["owner_id"] and r.send_status == 1 and r.ref_id.endswith(":09") for r in rows)
    morning_notice = next(r for r in rows if r.channel == "inapp")
    assert "确认需求" in morning_notice.content and "提交方案" in morning_notice.content

    data(report(client, login, t, completed_node_ids=[t["nodes"][0]["id"]]))
    clock[0] = afternoon
    assert registry.run_job(job.name).status == "success"
    assert registry.run_job(job.name).status == "skipped"
    second = [r for r in db.scalars(q) if r.ref_id.endswith(":15")]
    assert {r.channel for r in second} == {"inapp", "wecom_app"} and len(second) == 2
    assert all(r.user_id == t["owner_id"] and r.send_status == 1 for r in second)
    afternoon_notice = next(r for r in second if r.channel == "inapp")
    assert "确认需求" not in afternoon_notice.content and "提交方案" in afternoon_notice.content

    data(report(client, login, t, status="done", progress=100, completed_node_ids=[t["nodes"][1]["id"]]))
    clock[0] = morning + timedelta(days=1)
    assert registry.run_job(job.name).status == "success"
    assert len(db.scalars(q).all()) == 4


def test_transfer_project_keeps_old_owner_task_access(client, login, db, project):
    h = login("admin")
    old_id = uid(db, "xuhao"); new_id = uid(db, "xiekai")
    base = f"{BASE}/{project['id']}"
    data(client.put(base, headers=h, json={"name": project["name"], "owner_id": old_id}))
    t = data(client.post(base + "/tasks", headers=h, json={"title": "交接前任务", "owner_id": old_id, "due_date": "2026-10-25"}))
    result = data(client.put(base, headers=h, json={"name": project["name"], "owner_id": new_id}))
    assert result["owner_id"] == new_id and result["owner_name"] == db.get(SysUser, new_id).name
    old = data(client.get(base, headers=login("xuhao")))
    assert old["my_role"] == "member" and not old["can_manage"]
    assert data(report(client, login, t, "xuhao"))["progress"] == 40


def test_workbuddy_protocol_operations_tools(client, login, db, project):
    from tests.test_mcp import call, rpc
    t = task(client, login, db, project)
    token = data(client.post("/api/v1/auth/mcp-token/reset", headers=login("xiekai")))["token"]
    names = {x["name"] for x in rpc(client, token, "tools/list").json()["result"]["tools"]}
    assert {"ops.project_status", "ops.task_feedback"} <= names
    assert call(client, token, "ops.project_status", task_id=t["id"])["data"]["id"] == t["id"]
    r = call(client, token, "ops.task_feedback", task_id=t["id"], content="WorkBuddy 协议反馈验证", status="doing", progress=25)
    assert r["ok"] and r["data"]["progress"] == 25
    r = call(client, token, "ops.task_feedback", task_id=t["id"], content="已联系校方", status="doing")
    assert r["ok"] and r["data"]["progress"] == 25


def test_school_delete_cascades_equipment_income_and_tasks(client, login, db, project):
    h = login("admin"); base = f"{BASE}/{project['id']}"
    s = data(client.post(base + "/schools", headers=h, json={"name": "待删除学校", "labor_cost": "10.00"}))
    p = data(client.post(base + "/products", headers=h, json={"name": "删除测试终端", "reference_price": "100.00"}))
    data(client.post(base + f"/schools/{s['id']}/equipment", headers=h, json={"product_id": p["id"], "quantity": 2, "unit_price": "50.00"}))
    data(client.post(base + f"/schools/{s['id']}/income", headers=h, json={"income_date": "2026-10-20", "amount": "88.00"}))
    t = data(client.post(base + "/tasks", headers=h, json={"title": "绑定学校的任务", "owner_id": uid(db, "wujun"),
                                                           "due_date": "2026-10-25", "school_id": s["id"]}))
    member(client, login, db, project, role="viewer")
    assert client.request("DELETE", base + f"/schools/{s['id']}", headers=login("xiekai"), json=deletion_body()).status_code == 403
    result = data(client.request("DELETE", base + f"/schools/{s['id']}", headers=h, json=deletion_body()))
    assert result["equipment"] == 1 and result["incomes"] == 1 and result["tasks_detached"] == 1
    detail = data(client.get(base, headers=h))
    assert detail["schools"] == []
    assert Decimal(detail["financials"]["total_investment"]) == Decimal("0")
    assert db.get(OpsTask, t["id"]).school_id is None
