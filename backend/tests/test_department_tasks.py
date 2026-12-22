"""小聚实际任务、核对卡、回执和角色范围。仅用临时测试库，禁止向模型发送人事原件。"""
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.security import create_jwt
from app.models import HrEmployee, SysDepartment, SysUser, SysUserPermission
from app.services import kb_scope, xiaoju_business_catalog, xiaoju_service as service
from tests.conftest import data
from tests.test_hr_roster import _person

API = "/api/v1/assistant"
HR = "/api/v1/hr/roster"


@pytest.fixture(autouse=True)
def local_tasks(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda fn, *a: fn(*a))
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **k: pytest.fail("不应启动模型"))


def _submit(client, h, message, files=()):
    t = data(client.post(API + "/tasks", headers=h, json={"message": message, "attachment_ids": list(files)}))
    return data(client.get(API + "/tasks/" + t["id"], headers=h))


def _upload(client, h, name, content):
    return data(client.post(API + "/business/files", files={"file": (name, content.encode())}, headers=h))["id"]


def test_text_authority_revoke_and_card_isolation(db, client, login):
    editor = _person(db, "临时录入人", writer=True)
    employee = _person(db, "档案人员" + uuid4().hex[:4])
    db.commit()
    h = {"Authorization": "Bearer " + create_jwt(editor.id)[0]}
    msg = f"请登记人事档案，姓名：{employee.name}，工号：{uuid4().hex[:12]}，入职日期：2026-03-09"
    t = _submit(client, h, msg)
    assert t["state"] == "awaiting_confirmation"
    card = t["roster_plan"]
    assert card["create_count"] == 1
    assert not db.scalar(select(HrEmployee).where(HrEmployee.user_id == employee.id))
    route = HR + "/" + card["id"]
    assert client.get(route, headers=login("admin")).status_code == 404
    assert client.get(route, headers=login("huangqi")).status_code == 403
    session = data(client.get(API + "/sessions/" + t["session_id"], headers=h))
    assert employee.name not in str(session)
    perm = db.get(SysUserPermission, editor.id)
    perm.buttons = []
    db.commit()
    assert client.get(route, headers=h).status_code == 403
    assert client.post(route + "/confirm", json={"revision": card["revision"], "approve": True}, headers=h).status_code == 403
    assert client.get(API + "/tasks/" + t["id"], headers=h).status_code == 403
    assert not db.scalar(select(HrEmployee).where(HrEmployee.user_id == employee.id))


def test_multiple_tables_edit_confirm_and_retry(db, client, login):
    users = [_person(db, "合成" + uuid4().hex[:6]) for _ in range(2)]
    db.commit()
    h = login("dengxin")
    entries = [("信息登记表.csv", f"姓名,工号,入职日期,学历\n{u.name},{uuid4().hex[:12]},2026-02-01,本科\n") for u in users]
    files = [_upload(client, h, *item) for item in entries]
    t = _submit(client, h, "这两份在职人员表请归入人事中心", files)
    card = t["roster_plan"]
    assert card["create_count"] == 2
    route = HR + "/" + card["id"]
    card["rows"][0]["education"] = "硕士"
    edited = data(client.post(route + "/revise", json={"revision": card["revision"], "rows": card["rows"]}, headers=h))
    assert client.post(route + "/confirm", json={"revision": card["revision"], "approve": True}, headers=h).status_code == 409
    for _ in range(2):
        done = data(client.post(route + "/confirm", json={"revision": edited["revision"], "approve": True}, headers=h))
        assert done["state"] == "executed" and done["result"]["create_count"] == 2
    rows = db.scalars(select(HrEmployee).where(HrEmployee.user_id.in_([u.id for u in users]))).all()
    assert {r.user_id: r.education for r in rows} == {users[0].id: "硕士", users[1].id: "本科"}
    assert data(client.get(API + "/tasks/" + t["id"], headers=h))["state"] == "succeeded"
    preview = data(client.post(HR + "/preview", files=[("file", x) for x in entries], headers=h))
    assert preview["total"] == 2
    assert client.post(API + "/business/files", headers=login("huangqi"), files={"file": entries[0]}).status_code == 403
    assert client.post(API + "/tasks", headers=login("huangqi"), json={"message": "帮我在人事中心更新员工档案，姓名：张三，工号：A001"}).status_code == 403


def test_tender_two_cards_are_independent(client, login):
    h = login("xiekai")
    files = [_upload(client, h, f"招标文件{n}.txt", f"校园一期标书验收材料，编号 {n}，请逐份核实。") for n in [1, 2]]
    t = _submit(client, h, "上传到标书助手", files)
    assert t["state"] == "awaiting_confirmation"
    assert [x["operation_id"] for x in t["business_actions"]] == ["tender.upload"] * 2
    for n, a in enumerate(t["business_actions"]):
        res = data(client.post(API + "/business/actions/" + a["id"] + "/confirm", headers=h,
             json={"version": a["version"], "approve": True, "continue_workflow": False}))
        assert res["result"]["ok"]
        task = data(client.get(API + "/tasks/" + t["id"], headers=h))
        assert task["state"] == ("succeeded" if n else "awaiting_confirmation")


def test_archived_demo_departments_not_shown_or_selectable(db):
    parent = SysDepartment(name="演示归档", dept_code="DDEMO")
    db.add(parent)
    db.flush()
    db.add_all([SysDepartment(name="归档下级", dept_code="DEMOX", parent_id=parent.id),
                SysDepartment(name="（演示）总经办", dept_code="DEMOZ")])
    db.flush()
    u = db.scalar(select(SysUser).where(SysUser.wecom_userid == "admin"))
    p = build_principal(u)
    choices = {r["code"] for r in kb_scope.options(db, p)}
    assert "ZB" in choices and not choices & {"DDEMO", "DEMOX", "DEMOZ"}
    from app.core.response import BizError
    with pytest.raises(BizError):
        kb_scope.select_department(db, p, "DEMOX")
    assert not any("roster" in op.path for op in xiaoju_business_catalog.operations().values() if op.path.startswith("/api/v1/hr/"))


def test_department_ledger_rejects_hidden_owner_and_target(db):
    from app.services import intake_agent
    from app.core.response import BizError
    from dataclasses import replace
    p = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid == "songjia")))
    other = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == "huangqi"))
    p = replace(p, data_scope="self", menus={"imports", "opportunities"}, buttons={"opp:write"})
    rows = [{"_status": "ok", "owner_id": p.id}]
    intake_agent._check_ledger_rows(db, p, "opportunity", rows)
    with pytest.raises(BizError):
        intake_agent._check_ledger_rows(db, p, "opportunity", [{"_status": "ok", "owner_id": other}])
    with pytest.raises(BizError):
        intake_agent._check_ledger_rows(db, p, "payment", rows)
    with pytest.raises(BizError):
        intake_agent._check_ledger_rows(db, replace(p, buttons=set()), "opportunity", rows)


def test_chat_ledger_uses_scoped_tools_and_no_knowledge_copy(db, client, login, monkeypatch):
    from app.services import pi_bridge, intake_agent
    from tests.test_intake_agent import _book, _table_calls
    calls = []
    _table_calls(calls)
    def run(**kwargs):
        assert {s["name"] for s in kwargs["specs"]} == intake_agent.LEDGER_TOOLS
        for name, args in calls:
            assert kwargs["execute"](name, args)["ok"]
        return {"model": "fixture", "calls": len(calls)}
    monkeypatch.setattr(pi_bridge, "run", run)
    h = login("admin")
    content = _book({"合同": [["名称","客户","金额","签约日期","业务线"],
                                      ["测试项目"+uuid4().hex[:4],"示例客户",48000,"2026-10-01","数字校园"]]})
    f = data(client.post(API + "/business/files",files={"file":("合同信息表.xlsx", content)}, headers=h))
    task = _submit(client, h, "帮我把合同信息表导入合同台账", [f["id"]])
    assert task["state"] == "awaiting_confirmation", task.get("message")
    action = task["business_actions"][0]
    assert action["operation_id"] == "imports.decision"
    assert action["targets"]["统计"]["knowledge"] == 0
    ident = action["request"]["path"]["batch_id"]
    assert client.get("/api/v1/imports/"+str(ident), headers=login("songjia")).status_code == 404
    result = data(client.post(API+"/business/actions/"+action["id"]+"/confirm", headers=h,
                  json={"version":0,"approve":True,"continue_workflow":False}))
    assert result["result"]["ok"] and "写入 1 条" in result["result"]["message"]
