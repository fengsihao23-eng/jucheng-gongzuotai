"""Real routes, isolated transactions and synthetic documents only."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.timeutil import utcnow
from app.models import KbDocument, KbShareRequest, SysNotify, SysUser, KbImportPolicy
from app.services import kb_sharing, notify_service, kb_policy, kb_service
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_kb_imports import _docx

PATH = "/api/v1/kb/sharing"
POLICY = "/api/v1/admin/kb-import-review"


@pytest.fixture
def ctx(isolated_db,client,login,monkeypatch):
    db=isolated_db
    def who(name):
        return build_principal(db.scalar(select(SysUser).where(SysUser.wecom_userid==name)))
    me, owner, other = who("songjia"), who("wujun"), who("chenjing")
    heads = {"me":login("songjia"),"owner":login("wujun"),"other":login("chenjing"),"admin":login("admin")}
    delivered=[]
    monkeypatch.setattr(notify_service,"deliver_committed",lambda ids:delivered.extend(ids))
    marker=uuid4().hex
    def make(**opts):
        props=dict(title="测试文档"+marker, category="制度", content_text="测试正文"+marker, source="editor",
                 uploader_id=owner.id,source_doc_id=uuid4().hex, url="",visibility="dept",visible_depts=[owner.dept_code],
                 version="v1",status="published")
        doc=KbDocument(**{**props,**opts})
        db.add(doc)
        db.commit()
        return doc
    doc=make()
    body={"department_code":owner.dept_code,"recipient_id":owner.id,"topic":"流程说明"+marker,
          "purpose":"检查资料是否一致","assistant":True}
    def request(user="me",**fields):
        return client.post(PATH,headers=heads[user],json={**body,**fields})
    def pick(req):
        return data(client.get(f"{PATH}/{req['id']}/choices",headers=heads['owner'],
                    params={"q":marker}))["items"]
    def decide(req,action="approve",user="owner",**params):
        return client.post(f"{PATH}/{req['id']}/decision",headers=heads[user],
                           json={"version":req["version"],"action":action,**params})
    def approve(req, **kw):
        selected=next(i for i in pick(req) if i["id"]==doc.id)
        return data(decide(req,documents=[{"id":doc.id,"revision":selected["revision"]}], **kw))
    return SimpleNamespace(**locals())


def test_delivery_owner_inbox_and_no_enumeration(ctx):
    c=ctx
    assert c.client.get(PATH).status_code==401
    assert c.request(department_code=c.me.dept_code).status_code==400
    assert c.request(recipient_id=c.other.id).status_code==400
    assert c.request(assistant="true").status_code==400
    req=data(c.request())
    assert req["state"]=="pending" and req["can_cancel"] and not req["documents"]
    assert c.request().status_code==409
    assert len(c.delivered)==1
    item=c.db.get(SysNotify,c.delivered[0])
    assert item.user_id==c.owner.id and c.marker not in str([item.title,item.link,item.content])
    assert kb_sharing.eligible_notice(c.db,c.owner,item.ref_id)
    assert not kb_sharing.eligible_notice(c.db,c.other,item.ref_id)
    assert c.client.get(f"{PATH}/{req['id']}/choices",headers=c.heads['me']).status_code==404
    assert c.client.get(f"{PATH}/{req['id']}/choices",headers=c.heads['other']).status_code==404
    assert req["id"] in {r["id"] for r in data(c.client.get(PATH,headers=c.heads["owner"]))["inbox"]}
    assert c.marker not in c.client.get(PATH,headers=c.heads["other"]).text
    assert c.decide(req,user="admin").status_code==404
    data(c.request(topic="另一份工作说明"+c.marker))
    assert len(c.delivered)==1
    assert c.decide(req,user="me").status_code==403
    data(c.decide(req,"cancel","me"))
    assert not kb_sharing.eligible_notice(c.db,c.owner,item.ref_id)
    assert c.decide(req,"reject").status_code==409


def test_grants_are_narrow_and_never_change_normal_document_permissions(ctx):
    c=ctx
    for opts in ({"visibility":"private"},{"status":"pending"},{"status":"archived"},
                 {"visible_depts":[c.other.dept_code]}, {"content_text":"员工信息登记表 姓名 工号 性别"}):
        c.make(**opts)
    req=data(c.request())
    did=c.doc.id
    path=f"{PATH}/{req['id']}/documents/{did}"
    assert c.client.get(path,headers=c.heads["me"]).status_code==404
    assert [d["id"] for d in c.pick(req)]==[did]
    assert c.decide(req,documents=[{"id":did,"revision":"0"*64}]).status_code==409
    assert c.decide(req,days=365,documents=[]).status_code==400
    approved=c.approve(req,assistant=False)
    assert approved["state"]=="approved"
    resp=c.client.get(path,headers=c.heads["me"])
    assert "no-store" in resp.headers["cache-control"] and data(resp)["content_text"]==c.doc.content_text
    assert "file" not in data(resp) and "versions" not in data(resp)
    assert c.client.get(path,headers=c.heads["other"]).status_code==404
    assert c.client.get(path,headers=c.heads["owner"]).status_code==404
    assert kb_sharing.granted_ids(c.db,c.me)=={did} and not kb_sharing.granted_ids(c.db,c.me,assistant=True)
    assert not kb_service.can_view(c.db,c.me,c.doc)
    assert c.client.get(f"/api/v1/kb/docs/{did}",headers=c.heads["me"]).status_code==404
    assert c.client.get(f"/api/v1/kb/docs/{did}/chunks",headers=c.heads["me"]).status_code==404
    assert c.client.put(f"/api/v1/kb/docs/{did}",headers=c.heads["me"],json={"title":"not allowed"}).status_code==404
    assert c.client.get("/api/v1/kb/search",headers=c.heads["me"],params={"q":c.marker}).json()["data"]["total"]==0
    assert c.decide(approved,"revoke","me").status_code==403
    data(c.decide(approved,"revoke"))
    assert c.client.get(path,headers=c.heads["me"]).status_code==404


@pytest.mark.parametrize("change",["expire","archive","version","content","private","uploader_moved","reader_moved","disabled"])
def test_grant_cannot_survive_changed_facts(ctx,change):
    c=ctx
    req=data(c.request())
    approved=c.approve(req)
    assert kb_sharing.has_grant(c.db,c.me,c.doc,assistant=True)
    r=c.db.get(KbShareRequest,req["id"])
    if change=="expire":
        r.expires_at=utcnow()-timedelta(hours=1)
    elif change=="archive":
        c.doc.status="archived"
    elif change=="version":
        c.doc.version="v2"
    elif change=="content":
        c.doc.content_text="修改了正文"
    elif change=="private":
        c.doc.visibility="private"
    elif change=="uploader_moved":
        c.owner.user.department_id=c.other.user.department_id
    elif change=="reader_moved":
        c.me.user.department_id=c.other.user.department_id
    else:
        c.owner.user.status=2
    c.db.commit()
    assert not kb_sharing.has_grant(c.db,c.me,c.doc,assistant=True)
    assert c.client.get(f"{PATH}/{req['id']}/documents/{c.doc.id}",headers=c.heads["me"]).status_code==404
    assert not kb_sharing.eligible_notice(c.db,c.me,f"{r.id}:{approved['version']}")


def test_no_elevation_rejection_or_resubmission_from_old_version(ctx):
    c=ctx
    req=data(c.request(assistant=False))
    assert c.decide(req,assistant=True).status_code==400
    data(c.decide(req,"reject",note="请补用途"))
    assert c.decide(req,"reject").status_code==409
    assert not kb_sharing.granted_ids(c.db,c.me)
    assert len(c.delivered)==2


def test_switch_is_default_off_admin_only_and_checked_on_submission(ctx):
    c=ctx
    assert c.client.get(POLICY,headers=c.heads["me"]).status_code==403
    item=data(c.client.get(POLICY,headers=c.heads["admin"]))
    assert not item["enabled"]
    def set_policy(value,version,h="admin"):
        return c.client.put(POLICY,json={"enabled":value,"version":version},headers=c.heads[h])
    assert set_policy(True,item['version'],"me").status_code==403
    assert set_policy("true",item["version"]).status_code==400
    def submit():
        f=_docx("本项目的交付内容和项目阶段划分"+uuid4().hex)
        return data(c.client.post("/api/v1/kb/docs",headers=c.heads["me"],files={"file":("项目文件.docx",f)},
                                  data={"category":"制度"}))
    first=submit()
    assert first["status"]=="published" and first["department_code"]==c.me.dept_code
    assert c.client.get("/api/v1/kb/docs/"+str(first["id"]),headers=c.heads["other"]).status_code==404
    on=data(set_policy(True,item["version"]))
    assert on["enabled"] and set_policy(False,item["version"]).status_code==409
    assert data(c.client.get("/api/v1/kb/meta",headers=c.heads["me"]))["import_review_enabled"]
    pending=submit()
    assert pending["status"]=="pending"
    off=data(set_policy(False,on["version"]))
    assert not off["enabled"] and not kb_policy.enabled(c.db)
    assert submit()["status"]=="published"
    assert data(c.client.get("/api/v1/kb/docs/"+str(pending["id"]),headers=c.heads["me"]))["status"]=="pending"
    blocked=c.client.post("/api/v1/kb/docs",headers=c.heads["me"],files={"file":("员工登记表.docx",_docx("员工信息登记表"))},
                          data={"category":"制度"})
    assert blocked.status_code==400
    assert not c.db.scalar(select(KbImportPolicy.enabled).where(KbImportPolicy.id==1))


def test_legacy_single_department_and_conflicting_old_role_labels(ctx):
    c=ctx
    single=c.make(visible_depts=[],visibility="roles",visible_roles=["SC-01","SC-02"])
    ambiguous=c.make(visible_depts=[],visibility="roles",visible_roles=["SC-01","CW-02"])
    req=data(c.request())
    choices=c.pick(req)
    assert single.id in {row["id"] for row in choices}
    assert ambiguous.id not in {row["id"] for row in choices}
    selected=next(row for row in choices if row["id"]==single.id)
    single.status="archived"
    c.db.commit()
    assert c.decide(req,documents=[{"id":single.id,"revision":selected["revision"]}]).status_code==404


def test_concurrent_delegation_keeps_only_the_selected_version_and_recipient(ctx):
    c=ctx
    req=data(c.request())
    ids=[n.id for n in c.db.scalars(select(SysNotify).where(SysNotify.ref_type=="kb_share",
                                    SysNotify.ref_id==str(req["id"])+":1",SysNotify.channel=="wecom_app"))]
    assert len(ids)==1 and c.delivered==ids
    other_doc=c.make()
    choices=c.pick(req)
    allow=[{"id":r["id"],"revision":r["revision"]} for r in choices if r["id"] in (other_doc.id,c.doc.id)]
    approved=data(c.decide(req,documents=allow,days=2))
    assert approved["assistant"] and len(approved["documents"])==2
    assert c.decide(req,"reject").status_code==409
    assert not kb_sharing.eligible_notice(c.db,c.owner,str(req["id"])+":1")
    other_doc.content_text="只有这份文档发生过变化"
    c.db.commit()
    assert kb_sharing.granted_ids(c.db,c.me,assistant=True)=={c.doc.id}
    assert c.client.get(f"{PATH}/{req['id']}/documents/{other_doc.id}",headers=c.heads["me"]).status_code==404
    assert not c.client.get(f"{PATH}/{req['id']}/documents/{c.doc.id}",headers=c.heads["me"]).json()["code"]


def test_private_documents_not_auto_promoted_or_notified_on_default(ctx,monkeypatch):
    c=ctx
    monkeypatch.setattr(kb_service,"_notify_reviewers",lambda *a,**k:pytest.fail("审批关闭不应发审核消息"))
    content=_docx("项目验收事项及办理步骤"+uuid4().hex)
    item=data(c.client.post("/api/v1/kb/docs",headers=c.heads["me"],files={"file":("说明.docx",content)},
                            data={"category":"制度","visibility":"private"}))
    assert item["status"]=="published" and item["visibility"]=="private"
    assert c.client.get(f"/api/v1/kb/docs/{item['id']}",headers=c.heads["owner"]).status_code==404
    version=data(c.client.post(f"/api/v1/kb/docs/{item['id']}/version",headers=c.heads["me"],
                                 files={"file":("说明.docx",_docx("项目验收事项更新"+uuid4().hex))}))
    assert version["status"]=="published" and version["version"]=="v2" and version["visibility"]=="private"


def test_receiving_colleague_can_match_and_grant_selected_department_text(ctx):
    c = ctx
    peer = c.who("zhengyu")
    assert peer.dept_code == c.owner.dept_code and peer.id != c.owner.id
    doc = c.make(title="移动与电信固话方案对比及调整策略", category="业务资料", uploader_id=peer.id,
                 summary="座机资费摘要", content_text="区域通信方案的可用性分析 " + c.marker)
    assert not kb_service.can_review(c.db, c.owner, doc.category)
    c.make(title=doc.title, visible_depts=[c.other.dept_code])
    c.make(title=doc.title, content_text="员工档案 姓名 工号 入职日期")
    c.make(title=doc.title, status="pending")
    c.make(title=doc.title, visibility="private")
    req = data(c.request(assistant=False))
    url = f"{PATH}/{req['id']}/choices"
    for key in ("移动", "座机资费", "区域通信", "电信固话"):
        match = data(c.client.get(url, headers=c.heads["owner"], params={"q": key}))["items"]
        assert [row["id"] for row in match if row["title"] == doc.title] == [doc.id]
    selected = next(row for row in match if row["id"] == doc.id)
    grant = [{"id": doc.id, "revision": selected["revision"]}]
    assert c.decide(req, user="other", documents=grant).status_code == 404
    assert c.decide(req, assistant=True, documents=grant).status_code == 400
    approved = data(c.decide(req, assistant=False, documents=grant, days=3))
    assert approved["state"] == "approved" and not approved["assistant"]
    assert kb_sharing.granted_ids(c.db, c.me) == {doc.id}
    assert not kb_sharing.granted_ids(c.db, c.me, assistant=True)
    assert not kb_service.can_view(c.db, c.me, doc)
    doc.content_text += " 修订"
    c.db.commit()
    assert not kb_sharing.granted_ids(c.db, c.me)


def test_direct_tender_and_embedded_private_attachments_never_leave_the_department(ctx):
    import io
    from zipfile import ZipFile
    from app.models.ext_operation_audit import AuditChange
    from tests.test_kb_imports import _xlsx, _scan_pdf

    c = ctx
    buf = io.BytesIO(_docx("项目实施及验收工作方案", heading="测试方案"))
    with ZipFile(buf, "a") as archive:
        archive.writestr("word/embeddings/Sheet1.xlsx", _xlsx([["姓名", "工号", "入职日期"]]))
    req = data(c.request())
    for name, body in (("投标正文.docx", _docx("附件身份证号码 11010119900101001X")),
                       ("扫描原件.pdf", _scan_pdf()), ("内嵌文件.docx", buf.getvalue())):
        receipt = data(c.client.post("/api/v1/kb/direct", files={"file": (c.marker+name, body)},
                                     headers=c.heads["owner"]))
        doc = c.db.get(KbDocument, receipt["id"])
        assert kb_service.can_view(c.db, c.owner, doc)
        assert doc.id not in {row["id"] for row in c.pick(req)}
        selection = [{"id": doc.id, "revision": kb_sharing._revision(doc)}]
        assert c.decide(req, documents=selection).status_code == 404
        for table, field, key, masked in (
                ("kb_document", "id", doc.id, {"title", "content_text", "summary", "tags"}),
                ("kb_chunk", "doc_id", doc.id, {"terms", "heading", "chunk_text"}),
                ("sys_file", "id", doc.file_id, {"storage_key", "filename", "sha256"})):
            audit = c.db.scalar(select(AuditChange).where(AuditChange.table_name == table,
                                AuditChange.after[field].as_integer() == key))
            assert audit and not masked.intersection(audit.after)
