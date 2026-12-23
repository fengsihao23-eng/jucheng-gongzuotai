"""No real documents, live models, remote credentials, or external messages."""
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app import services
from app.core.config import settings
from app.integration import llm
from app.models import KbDocument, SysUser
from app.services import xiaoju_service as service, xiaoju_shared as shared
from tests.conftest import data

ROOT = "/api/v1/assistant"


@pytest.fixture
def sharing(monkeypatch, db, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service._executor, "submit", lambda fn, *args: fn(*args))
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **kw: pytest.fail("不能启动写入、联网或工作区工具"))
    monkeypatch.setattr(service, "runtime_info", lambda: {"available": True})
    owner = db.scalar(select(SysUser).where(SysUser.wecom_userid == "songjia"))
    dept = "CW" if owner.dept_code != "CW" else "CP"
    doc = KbDocument(source="editor", source_doc_id=uuid4().hex, visibility="dept",
                     visible_depts=[dept], title="跨部门合成验收指南", category="制度", url="https://example.invalid",
                     content_text="资料编号为 SAMPLE-RAVEN，请于每月5日完成。", version="v1", status="published")
    db.add(doc)
    db.commit()
    grant = SimpleNamespace(assistant=True, id="original", doc=doc, calls=[])

    def identity(db, p, d, *, assistant=False):
        return grant.id if (assistant and p.id == owner.id and grant.assistant and d.id == doc.id) else None

    mock = SimpleNamespace(grant_identity=identity, granted_ids=lambda db, p, **kw: {doc.id} if identity(db, p, doc, **kw) else set(),
                           grant_link=lambda db, p, d, **kw: f"/kb?share=12&doc_shared={d.id}" if identity(db, p, d, **kw) else None)
    monkeypatch.setattr(services, "kb_sharing", mock, raising=False)
    def model(system, question, **kwargs):
        assert "SAMPLE-RAVEN" in question and "example.invalid" not in question
        grant.calls.append(question)
        return "每月5日办理。"
    monkeypatch.setattr(llm, "complete", model)
    yield grant
    db.rollback()
    db.execute(delete(KbDocument).where(KbDocument.id == doc.id))
    db.commit()


def submit(client, h, message, **extra):
    task = data(client.post(ROOT+"/tasks", headers=h, json={"message":message,"business_enabled":True,**extra}))
    return data(client.get(ROOT+"/tasks/"+task["id"], headers=h))


def prompt(grant):
    return f"查阅已授权的知识文档 #{grant.doc.id}，请提炼关键要点并标注出处。"


def test_readonly_followup_no_broad_kb_or_export(sharing, client, login):
    h = login("songjia")
    task = submit(client,h,prompt(sharing))
    assert task["state"] == "succeeded" and task["shared_read_only"] and task["message"] == "每月5日办理。"
    assert not task["business_actions"] and not task["artifacts"] and not task["business_results"]
    assert task["links"] == [{"label":"查阅《跨部门合成验收指南》","path":f"/kb?share=12&doc_shared={sharing.doc.id}"}]
    assert "shared_grants" not in task
    for suffix in ["", "/chunks"]:
        assert client.get(f"/api/v1/kb/docs/{sharing.doc.id}"+suffix,
                          headers={**h,"X-Xiaoju-Business":"kb.doc"}).status_code == 404
    assert client.get(f"{ROOT}/tasks/{task['id']}/report?format=docx",headers=h).status_code == 403
    session = f"{ROOT}/sessions/{task['session_id']}"
    assert client.post(session+"/fork",headers=h).status_code == 403
    assert data(client.get(session,headers=h))["messages"][-1]["shared_read_only"]
    follow = submit(client,h,"可以告诉我具体日期吗",session_id=task["session_id"])
    assert follow["state"] == "succeeded" and len(sharing.calls) == 2
    refuse = submit(client,h,"请转发给同事",session_id=task["session_id"])
    assert refuse["state"] == "waiting_input" and len(sharing.calls) == 2
    assert client.post(ROOT+"/tasks",headers=h,json={"session_id":task["session_id"],"message":"搜索资料",
                                                     "business_enabled":True,"web_search":True}).status_code == 400


@pytest.mark.parametrize("reason",["revoked","reissued","version","archived"])
def test_old_answers_unavailable_after_grant_or_source_change(sharing, client, login, db, reason):
    h=login("songjia")
    task=submit(client,h,prompt(sharing))
    assert task["state"]=="succeeded"
    if reason == "revoked":
        sharing.assistant=False
    if reason == "reissued":
        sharing.id="different"
    if reason == "version":
        sharing.doc.version="v2"
    if reason == "archived":
        sharing.doc.status="archived"
    db.commit()
    assert client.get(ROOT+"/tasks/"+task["id"],headers=h).status_code==403
    assert client.get(ROOT+"/sessions/"+task["session_id"],headers=h).status_code==403
    assert task["session_id"] not in client.get(ROOT+"/sessions",headers=h).text


def test_only_read_and_other_requester_never_disclose_existence(sharing, client, login):
    h=login("songjia")
    cross=submit(client,login("chenjing"),prompt(sharing))
    sharing.assistant=False
    missing=submit(client,h,"查阅已授权的知识文档 #9999999")
    read_only=submit(client,h,prompt(sharing))
    assert cross["message"]==missing["message"]==read_only["message"]
    assert read_only["links"][0]["path"]=="/kb?share=new"
    assert not sharing.calls and "合成验收指南" not in str(read_only)


def test_revoked_in_flight_never_returns_answer(sharing, client, login, monkeypatch):
    def revoke(*args,**kw):
        sharing.assistant=False
        return "即将失效的内容"
    monkeypatch.setattr(llm,"complete",revoke)
    response=submit(client,login("songjia"),prompt(sharing))
    assert response["state"]=="waiting_input" and "即将失效的内容" not in str(response)


def test_only_authorized_excerpts_and_explicit_company_mode(sharing, client, login, monkeypatch):
    h=login("songjia")
    monkeypatch.setattr(llm,"complete",lambda *a,**k:None)
    result=submit(client,h,"请从已授权的资料里找验收指南")
    assert result["state"]=="succeeded" and "SAMPLE-RAVEN" in result["message"]
    for web,business in ((True,True),(True,False),(False,False)):
        blocked=client.post(ROOT+"/tasks",headers=h,json={"web_search":web,"business_enabled":business,"message":prompt(sharing)})
        assert blocked.status_code==400


def test_real_approval_scope_and_revocation(db, client, login, monkeypatch, tmp_path):
    from app.core.deps import build_principal
    from app.models import KbShareRequest, LogOperation
    from app.services import kb_sharing as service_acl
    from tests.test_kb_editor import _member

    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(service._executor, "submit", lambda fn, *args: fn(*args))
    monkeypatch.setattr(service.subprocess, "Popen", lambda *a, **kw: pytest.fail("不能向通用代理发文档"))
    monkeypatch.setattr(service_acl, "_alert", lambda *a,**k:None)
    monkeypatch.setattr(llm, "complete", lambda *a, **k:None)
    h = login("songjia")
    employee = build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid=="songjia")))
    author = _member(db, "CP" if employee.dept_code=="CW" else "CW")
    doc = KbDocument(source="editor", source_doc_id=uuid4().hex, visibility="dept",
                     visible_depts=[author.dept_code], title="物资归档要求", category="制度", url="",
                     content_text="月底要提供红色验收附件。", version="v1", status="published", uploader_id=author.id)
    db.add(doc)
    db.flush()
    did, uid = doc.id, author.id
    request_ids=[]
    question=f"查阅已授权的知识文档 #{did}，请提炼关键要点并标注出处。"
    try:
        for flag in (False, True):
            item=service_acl.create(db,employee,author.dept_code,"物资归档核对","测试资料",flag,recipient_id=uid)
            request_ids.append(item["id"])
            choices=service_acl.choices(db,author,item["id"])
            revision=next(r["revision"] for r in choices if r["id"]==did)
            approval=service_acl.decide(db,author,item["id"],item["version"],"approve",
                                        [{"id":did,"revision":revision}],assistant=flag)
            db.commit()
            task=submit(client,h,question)
            if not flag:
                assert task["state"]=="waiting_input" and "红色验收附件" not in str(task)
                continue
            assert task["state"]=="succeeded" and "红色验收附件" in task["message"]
            natural=submit(client,h,f"帮我查一下{author.user.department.name}的物资归档制度")
            assert natural["state"]=="succeeded" and "红色验收附件" in natural["message"]
            service_acl.decide(db,author,item["id"],approval["version"],"revoke")
            db.commit()
            assert client.get(ROOT+"/sessions/"+task["session_id"],headers=h).status_code==403
            assert client.get(ROOT+"/tasks/"+task["id"],headers=h).status_code==403
            assert submit(client,h,question)["state"]=="waiting_input"
    finally:
        db.rollback()
        db.execute(delete(KbShareRequest).where(KbShareRequest.id.in_(request_ids)))
        db.execute(delete(KbDocument).where(KbDocument.id==did))
        db.execute(delete(LogOperation).where(LogOperation.user_id==uid))
        db.execute(delete(SysUser).where(SysUser.id==uid))
        db.commit()


def test_long_bid_can_use_late_passage():
    page=shared._passages("早" * 14000 + "设备标识物资" + "晚" * 20000, ["标识", "物资"])
    assert "设备标识物资" in page and "节选" in page and len(page)<10500
