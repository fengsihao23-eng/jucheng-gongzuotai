"""独立数据来源、扫码快照、选择材料和确认时撤权。所有外部响应均为本地合成。"""
import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.response import BizError
from app.models import SysUser, ImportBatch
from app.services import xiaoju_business_state as state, xiaoju_modes as modes, xiaoju_service as service
from app.services import xiaoju_sessions as sessions, xiaoju_tools, wecom_cli_service as cli
from tests.conftest import data
from tests.test_wecom_import import remote, preview, smart_responses, select_table

API = "/api/v1/assistant"
ATTACH = "/api/v1/imports/wecom/attach"


@pytest.mark.parametrize("web,business,mode", [(False, False, "office"), (False, True, "business"),
                                                 (True, False, "web"), (True, True, "combined")])
def test_two_independent_flags(db, client, login, tmp_path, monkeypatch, web, business, mode):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    monkeypatch.setattr(service._executor, "submit", lambda *args: None)
    h = login("huangqi")
    body = {"message": "联网主题：校园数字化\n结合部门知识库，给出建议", "request_id": uuid.uuid4().hex,
            "business_enabled": business, "web_search": web}
    result = data(client.post(API + "/tasks", json=body, headers=h))
    assert result["source_mode"] == mode and result["web_search"] is web
    assert result["business_enabled"] is business
    names = {t["name"] for t in modes.tools_for(xiaoju_tools.TOOL_SPECS, mode)}
    assert ("execute_business_operation" in names) is business
    assert ("read_web_source" in names) is web
    if not business:
        assert "prepare_task_feedback" not in names
    if web:
        assert "connect_enterprise" not in names
    for key in ("business_enabled", "web_search"):
        assert client.post(API + "/tasks", json={**body, key: not body[key]}, headers=h).status_code == 409


def test_public_topic_and_model_history_are_separate():
    assert modes.public_topic("上网查找教育数字化政策，结合本部门内部资料生成报告") == "教育数字化政策"
    assert modes.public_topic("请核对我的回款。联网主题：智慧校园\n内部数据不能公开") == "智慧校园"
    for msg in ("公司内部的项目回款", "联网查询某人13812345678", "搜索工号或员工姓名", "联网查我的回款"):
        with pytest.raises(BizError):
            modes.public_topic(msg)
    turns = [{"role":"user", "text":m, "source_mode":m} for m in ("business", "web", "combined", "office")]
    turns.append({"role":"assistant","text":"工资","source_mode":"business","personnel":True})
    for m in ("business", "web", "office", "combined"):
        assert modes.history(turns,m)==[{"role":"user","content":m}]


def test_wecom_select_belongs_to_actor_and_source(remote, db, client, login):
    uid, manifest, calls, responses = remote
    h = login("songjia")
    responses["doc.contents.get"] = {"name":"测试文档","content":"资料内容以这份正式确认的测试记录为准。","version":1}
    s = preview(client, h, "https://doc.weixin.qq.com/doc/test_1")
    body = {"destination":"assistant","source_ids":[s["id"]]}
    assert client.post(ATTACH,headers=login("admin"),json=body).status_code==404
    assert client.post(ATTACH,headers=h,json={**body,"destination":"roster"}).status_code==403
    assert client.post(ATTACH,headers=h,json={**body,"source_ids":[s["id"],s["id"]]}).status_code==400
    before = set(db.scalars(select(ImportBatch.id)))
    saved = data(client.post(ATTACH,headers=h,json=body))
    file = saved["files"][0]
    assert file["filename"].endswith(".md")
    assert "正式确认" in state.attachment(file["id"], uid)[1].read_text()
    from app.services import xiaoju_business as business
    receipt = business.BusinessExecutor(uid).execute("attachments.preview", {"body": {"file_id": file["id"]}})
    assert "正式确认" in str(business.read_result(receipt["result_id"], uid)["data"])
    assert before == set(db.scalars(select(ImportBatch.id)))
    responses["doc.contents.get"]["version"] = 2
    assert client.post(ATTACH,headers=h,json=body).status_code==409
    manifest["binding_id"] = uuid.uuid4().hex
    with pytest.raises(BizError):
        state.attachment(file["id"], uid)
    with pytest.raises(BizError):
        business.read_result(receipt["result_id"], uid)
    assert client.post(ATTACH,headers=h,json=body).status_code==403


def test_table_attach_revalidates_cells_and_smart_fields(remote, db, client, login):
    _, _, _, responses = remote
    h = login("songjia")
    smart_responses(responses)
    s = preview(client,h,"https://doc.weixin.qq.com/smartsheet/ledger")
    ready = select_table(client,h,s)
    body = {"source_ids":[ready["id"]],"destination":"assistant"}
    assert data(client.post(ATTACH,headers=h,json=body))["files"][0]["filename"].endswith(".xlsx")
    smart_responses(responses)
    assert client.post(ATTACH,headers=h,json=body).status_code==409


def test_binding_transition_cannot_reassign_conversation(db, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "storage_dir",tmp_path / "files")
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid=="songjia"))
    value = sessions.create(uid)
    sid = value["id"]
    fresh = {**value["scope"], "connection":uuid.uuid4().hex, "cli":True}
    monkeypatch.setattr(sessions,"scope",lambda _uid:fresh)
    sessions.accept_first_binding(uid,sid)
    sessions.load(uid,sid)
    fresh["connection"] = uuid.uuid4().hex
    with pytest.raises(BizError):
        sessions.accept_first_binding(uid,sid)
    with pytest.raises(BizError):
        sessions.refresh_connection_scope(uid, sid)
    with pytest.raises(BizError):
        sessions.load(uid,sid)


def test_wecom_hr_rechecks_source_on_confirmation(db, client, login, monkeypatch, tmp_path):
    from app.core.response import forbidden
    from app.models import HrEmployee
    from tests.test_hr_roster import _person
    monkeypatch.setattr(settings, "storage_dir",tmp_path / "files")
    u = _person(db,"核对"+uuid.uuid4().hex[:7])
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid=="dengxin"))
    db.commit()
    manifest = {"user_id":uid, "binding_id":uuid.uuid4().hex}
    def owner(user_id, binding_id=None):
        if user_id!=uid or binding_id and binding_id!=manifest["binding_id"]:
            raise forbidden("绑定已更换")
        return manifest
    monkeypatch.setattr(cli,"_owned",owner)
    responses = {"sheet.workbook.get":{"sheets":[{"sheet_id":"a", "name":"登记", "range":"A1:C2"}]},
        "sheet.cells.get":{"actual_range":"A1:C2", "truncated":False,
            "cells":[[{"value":k} for k in ["姓名","工号","入职日期"]],[{"value":k} for k in [u.name,uuid.uuid4().hex[:8],"2026-03-05"]]]}}
    monkeypatch.setattr(cli,"import_read",lambda user,method,*args:responses[method])
    h=login("dengxin")
    source=preview(client,h,"https://doc.weixin.qq.com/sheet/hr_test")
    table=select_table(client,h,source,"a")
    card=data(client.post(ATTACH,headers=h,json={"source_ids":[table["id"]],"destination":"roster"}))
    route="/api/v1/hr/roster/"+card["id"]+"/confirm"
    assert card["create_count"]==1
    responses["sheet.cells.get"]["cells"][1][2]={"value":"2026-04-01"}
    assert client.post(route,headers=h,json={"revision":card["revision"],"approve":True}).status_code==409
    manifest["binding_id"]=uuid.uuid4().hex
    assert client.post(route,headers=h,json={"revision":card["revision"],"approve":True}).status_code==403
    assert not db.scalar(select(HrEmployee.id).where(HrEmployee.user_id==u.id))
