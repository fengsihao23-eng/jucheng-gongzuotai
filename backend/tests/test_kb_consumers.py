"""导入回执、原件、客服、HR 和标书按当前部门读取知识。"""
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import BizError
from app.core.storage import save_bytes
from app.models import (CleanJob, CsTicket, ImportBatch, KbDocument, ProdGeneration,
                        SysDepartment, SysUser)
from app.services import (cs_service, hr_service, import_service, intake_access, intake_agent,
                          kb_service as kb, record_followup_targets, record_removals, tender_service as tender)


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    from app.integration import llm
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(llm, "enabled", lambda: False)
    kb.invalidate_index()
    yield
    kb.invalidate_index()


def _person(db, department):
    dep = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == department))
    person = SysUser(wecom_userid="consumer-" + uuid4().hex, name="测试人员", department=dep, workbench_enabled=True)
    db.add(person)
    db.flush()
    viewer = build_principal(person)
    viewer.menus.add("tender")
    return viewer


def _file(db, p, key, category="kb", body=b"kb body"):
    return save_bytes(db, data=body, filename="example.txt", category=category, key=key, uploader_id=p.id)


def _doc(db, p, category="客服"):
    source = uuid4().hex
    body = "## 排查步骤\n1. 紫鹭故障校验规范规定检查电流采样。"
    file = _file(db, p, "kb/" + source, body=body.encode())
    doc = KbDocument(source="upload", source_doc_id=source, title="紫鹭故障校验规范", category=category,
                     status="published", content_text=body, uploader_id=p.id, sha256=file.sha256,
                     file_id=file.id, visibility="dept", visible_depts=[p.dept_code], url="https://example.org/" + source)
    db.add(doc)
    db.flush()
    kb._rebuild_chunks(db, doc)
    db.flush()
    kb.invalidate_index()
    return doc, file


def _batch(db, p, doc, handler):
    file = _file(db, p, "import/" + uuid4().hex, category="import")
    raw = _file(db, p, "import/" + uuid4().hex, category="import")
    row = ImportBatch(filename="原始参考.txt", file_id=file.id, size=file.size, sha256=doc.sha256,
                      uploader_id=p.id, dept_code=p.dept_code, handler_id=handler.id, kind="document", route="kb",
                      status="done", kb_doc_id=doc.id, content=doc.content_text,
                      suggestion={"preview": "原始摘录", "external_source": {"raw_file_id": raw.id}})
    db.add(row)
    db.flush()
    return row, file, raw


def test_hr_search_is_scoped_to_questioner(db):
    owner, peer, outsider = _person(db, "CW"), _person(db, "CW"), _person(db, "CP")
    doc, _ = _doc(db, owner, "制度")
    assert doc.url in str(hr_service.answer(db, peer.user, doc.title))
    assert doc.url not in str(hr_service.answer(db, outsider.user, doc.title))


def test_ticket_rechecks_steps_and_generated_reply(db):
    owner, peer, outsider = _person(db, "CW"), _person(db, "CW"), _person(db, "CP")
    doc, _ = _doc(db, owner)
    result = cs_service.register_ticket(db, fields={"problem_desc": doc.title}, user=owner.user)
    ticket = db.get(CsTicket, result["ticket"]["id"])
    assert doc.url in str(cs_service.detail(db, ticket, viewer=peer)["suggestion"])
    assert not cs_service.detail(db, ticket, viewer=outsider)["suggestion"]
    assert cs_service._kb_steps(db, doc.id, viewer=outsider) == ([], None)
    with pytest.raises(BizError):
        cs_service.mark_reply_adopted(db, ticket, viewer=outsider)
    assert cs_service.mark_reply_adopted(db, ticket, viewer=peer)["adopted"]
    doc.content_text = "## 修订\n修订后的版本中不再包含校验规范。"
    kb._rebuild_chunks(db, doc)
    db.flush()
    assert not cs_service.detail(db, ticket, viewer=peer)["suggestion"]
    # 老版本没有分块编号，之后修改工单也不能让旧回复重新出现。
    legacy = [{k: v for k, v in ref.items() if k != "chunk_id"} for ref in ticket.suggestion["kb"]]
    ticket.suggestion = {**ticket.suggestion, "kb": legacy, "generated_at": "2020-01-01T08:00:00+08:00"}
    db.flush()
    assert not cs_service.detail(db, ticket, viewer=peer)["suggestion"]


def test_tender_templates_citations_and_signed_exports(db):
    owner, peer, outsider = _person(db, "CW"), _person(db, "CW"), _person(db, "CP")
    doc, _ = _doc(db, owner, "方案模板")
    assert tender._template_chunk(db, doc.source_doc_id, "排查", viewer=peer)
    assert not tender._template_chunk(db, doc.source_doc_id, "排查", viewer=outsider)
    assert doc.id in {x["id"] for x in tender.presales_library(db, viewer=peer)["方案模板"]}
    assert doc.id not in {x["id"] for x in tender.presales_library(db, viewer=outsider)["方案模板"]}
    refs = tender._kb_evidence(db, doc.title, viewer=peer)
    assert refs[0]["doc_id"] == doc.id and doc.url not in str(tender._kb_evidence(db, doc.title, viewer=outsider))
    g = ProdGeneration(gen_type="presales", title="生成的方案", sections=[{"heading": "正文", "body": "参考版本",
        "citations": [{"n": 1, **refs[0]}]}], engine="rule", created_by=owner.id)
    db.add(g)
    db.flush()
    assert record_followup_targets.resolve(db, peer, "tender-generation", {"id": str(g.id)}).title == g.title
    with pytest.raises(BizError):
        record_followup_targets.resolve(db, outsider, "tender-generation", {"id": str(g.id)})
    file = tender.export_generation(db, g, peer.id)
    assert intake_access.needs_file_access(file)
    intake_access.require_file_access(db, peer, file)
    with pytest.raises(BizError):
        intake_access.require_file_access(db, outsider, file)
    g.sections = [{"citations": [], "other_sources": refs}]  # 模型转述后没写序号
    db.flush()
    assert not tender.can_read_result(db, outsider, g)
    assert tender.can_read_result(db, owner, g)
    doc.status = "archived"
    db.flush()
    assert not tender.can_read_result(db, peer, g)
    with pytest.raises(BizError):
        intake_access.require_file_access(db, peer, file)


def test_import_links_and_older_versions_follow_current_document(db):
    owner, handler = _person(db, "CW"), _person(db, "CP")
    handler.buttons.add("imports:handle")
    handler.data_scope = "all"
    doc, original = _doc(db, owner)
    previous = _file(db, owner, original.storage_key)
    row, upload, raw = _batch(db, owner, doc, handler)
    copy = CleanJob(target="contract", status="preview", filename=row.filename, created_by=handler.id,
                    mapping={"import_batch_id": row.id}, file_id=upload.id)
    db.add(copy)
    db.flush()
    with pytest.raises(BizError):
        intake_access.get_clean_job(db, handler, copy.id)
    assert import_service._get(db, owner, row.id) == row
    assert row.id not in {x["id"] for x in import_service.list_batches(db, handler, "all")["items"]}
    for action in [lambda: import_service._get(db, handler, row.id), lambda: import_service.view(db, row, handler)]:
        with pytest.raises(BizError):
            action()
    for file in (previous, original, upload, raw):
        intake_access.require_file_access(db, owner, file)
        with pytest.raises(BizError):
            intake_access.require_file_access(db, handler, file)
    record_removals.mark(db, owner, "kb_document", doc.id, name=doc.title)
    db.flush()
    for file in (previous, original, upload, raw):
        with pytest.raises(BizError):
            intake_access.require_file_access(db, owner, file)
    with pytest.raises(BizError):
        import_service._get(db, owner, row.id)


def test_duplicate_references_must_remain_visible_to_both_parties(db):
    owner, outsider, lead = _person(db, "CW"), _person(db, "CP"), _person(db, "ZB")
    doc, _ = _doc(db, owner)
    row, _, _ = _batch(db, outsider, doc, lead)
    row.kb_doc_id = None
    row.route = "agent"
    row.status = "pending"
    row.suggestion = {"agent_plan": {"version": "v", "state": "draft", "steps": [
        {"kind": "knowledge", "title": "资料归档", "page": "/kb", "category": "客服",
         "state": "draft", "duplicate": True, "duplicate_doc_id": doc.id}]}}
    db.flush()
    assert not intake_agent._visible_duplicate(db, lead, row)
    view = import_service.view(db, row, outsider)
    assert "duplicate_doc_id" not in str(view) and "agent_plan" not in view["suggestion"]
    with pytest.raises(BizError):
        intake_agent.decide(db, outsider, row.id, "v", True)
