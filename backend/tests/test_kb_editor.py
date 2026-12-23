"""部门协作正文、文件版本、检索和只读 AI 整理。只使用测试用户及模型替身。"""
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.deps import build_principal
from app.core.response import BizError
from app.core.storage import read_bytes
from app.integration import llm
from app.models import KbChunk, KbDocument, SysDepartment, SysFile, SysUser
from app.services import kb_editor as editor, kb_service as kb
from app.services.intake_access import require_file_access


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(kb, "_notify_reviewers", lambda *args, **kwargs: None)
    monkeypatch.setattr(llm, "complete", lambda *args, **kwargs: None)
    yield
    kb.invalidate_index()


def _member(db, department="CW"):
    dep = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == department))
    assert dep
    user = SysUser(name="测试编辑", wecom_userid="kb-editor-" + uuid4().hex, department=dep,
                   workbench_enabled=True, status=1)
    db.add(user)
    db.flush()
    return build_principal(user)


def _entry(**kw):
    return editor.EntryIn(**{"title": "设备交接办法", "content_text": "填写原账簿标识，主管在 5 日内签字。",
                            "tags": ["设备", "设备", "交接"], "category": "制度", "subcategory": "行政制度",
                            "department_code": "CW", **kw})


def _hits(db, p, q):
    return [item["doc_id"] for item in kb.search(db, q, viewer=p, limit=50)]


def test_entry_versions_and_reindex(db):
    author, peer = _member(db), _member(db)
    d = editor.save(db, author, _entry())
    assert (d.source, d.status, d.visibility, d.visible_depts) == ("editor", "published", "dept", ["CW"])
    assert d.tags == ["设备", "交接"] and d.version == "v1"
    old = editor.revision(d)
    first = db.get(SysFile, d.file_id)
    db.expire(d)
    assert old == editor.revision(d) and editor.can_write(db, peer, d)
    assert d.id in _hits(db, peer, "原账簿标识")
    update = _entry(title="设备交接记录", content_text="## 验收\n取得蓝色签收凭证后完成移交。", expected_revision=old)
    d = editor.save(db, peer, update, d.id)
    assert d.uploader_id == author.id and d.file_id != first.id
    assert d.version == "v2" and old != editor.revision(d)
    assert read_bytes(first).decode() == _entry().content_text
    second = db.get(SysFile, d.file_id)
    assert second.uploader_id == peer.id and read_bytes(second).decode() == update.content_text
    assert second.storage_key == first.storage_key
    require_file_access(db, author, first)
    assert d.id not in _hits(db, peer, "原账簿标识") and d.id in _hits(db, peer, "蓝色签收凭证")
    assert db.scalar(select(KbChunk).where(KbChunk.doc_id == d.id)).heading == "验收"
    for stale in [old, None]:
        with pytest.raises(BizError) as caught:
            editor.save(db, author, _entry(expected_revision=stale), d.id)
        assert caught.value.http_status == 409
    assert d.content_text == update.content_text
    assert [f["version"] for f in kb.get_doc(db, d.id, author)["versions"]] == [2, 1]


def test_read_access_is_not_write_access(db, monkeypatch):
    author, outsider, reader = _member(db), _member(db, "CP"), _member(db, "ZB")
    doc = editor.save(db, author, _entry())
    with pytest.raises(BizError):
        editor.save(db, outsider, _entry())
    with pytest.raises(BizError):
        editor.save(db, author, _entry(department_code="CP", expected_revision=editor.revision(doc)), doc.id)
    reader.role_codes = ["EMP"]
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("无权限时不调用模型"))
    for p in (outsider, reader):
        assert not editor.can_write(db, p, doc)
        with pytest.raises(BizError):
            editor.save(db, p, _entry(expected_revision=editor.revision(doc)), doc.id)
        with pytest.raises(BizError):
            editor.organize(db, p, editor.OrganizeIn(doc_id=doc.id, instruction="整理"))
    author.menus.discard("kb")
    assert not editor.can_write(db, author, doc)
    with pytest.raises(BizError):
        editor.save(db, author, _entry())
    with pytest.raises(BizError):
        editor.organize(db, author, editor.OrganizeIn(instruction="起草通告"))


def test_uploaded_file_is_preserved_and_changes_need_review(kb_review_enabled, db, monkeypatch):
    owner, peer = _member(db), _member(db)
    owner.role_codes = ["RS-01"]
    raw = "设备交接记录原件，主管在 5 日内签字。".encode()
    doc = kb.upload_document(db, owner, data=raw, filename="交接原始文件.txt", title="交接办法", category="制度",
                             visibility="dept", visible_depts=["CW"], content=raw.decode())
    assert doc.status == "published"
    original = (doc.file_id, doc.sha256, doc.source_doc_id, doc.uploader_id, doc.source)
    notice = []
    monkeypatch.setattr(kb, "_notify_reviewers", lambda db, doc, name, editor_id: notice.append((doc.id, editor_id)))
    doc = editor.save(db, peer, _entry(expected_revision=editor.revision(doc)), doc.id)
    assert (doc.file_id, doc.sha256, doc.source_doc_id, doc.uploader_id, doc.source) == original
    assert doc.status == "pending" and doc.reviewer_id is None and notice == [(doc.id, peer.id)]
    assert read_bytes(db.get(SysFile, doc.file_id)) == raw
    assert doc.id not in _hits(db, peer, "原账簿标识")
    assert not editor.can_write(db, peer, doc)
    versions = kb.get_doc(db, doc.id, owner)["versions"]
    assert [x["version"] for x in versions] == [2, 1]
    assert read_bytes(db.get(SysFile, versions[0]["id"])).decode() == _entry().content_text
    doc = editor.save(db, owner, _entry(expected_revision=editor.revision(doc)), doc.id)
    assert doc.status == "published" and doc.reviewer_id == owner.id
    assert doc.id in _hits(db, peer, "原账簿标识")


def test_protected_content_cannot_be_replaced(db):
    author, peer = _member(db), _member(db)
    doc = editor.save(db, author, _entry())
    doc.visibility = "private"
    peer.role_codes = ["RS-01"]
    assert editor.can_write(db, author, doc) and not editor.can_write(db, peer, doc)
    doc.status = "archived"
    assert not editor.can_write(db, author, doc)
    doc.status, doc.visibility = "published", "dept"
    for source in ("local", "lexiang"):
        doc.source = source
        db.flush()
        assert not editor.can_write(db, author, doc)
        with pytest.raises(BizError):
            editor.save(db, author, _entry(expected_revision=editor.revision(doc)), doc.id)


def test_organize_only_returns_suggestion(db, monkeypatch):
    author = _member(db)
    doc = editor.save(db, author, _entry())
    old = editor.revision(doc)
    before = db.scalar(select(func.count(SysFile.id)))

    def suggest(system, prompt, **options):
        data = json.loads(prompt)
        assert data["draft"]["content_text"] == _entry().content_text
        assert data["instruction"] == "整理成步骤" and options["json_mode"]
        return json.dumps({"title": "设备交接步骤", "content_text": "1. 填写原账簿标识。\n2. 主管在 5 日内签字。",
                           "summary": "交接、签字", "tags": ["设备", "交接"], "category": "制度", "subcategory": "行政制度",
                           "visibility": "all", "expected_revision": "无效", "department_code": "CP"}, ensure_ascii=False)

    monkeypatch.setattr(llm, "complete", suggest)
    answer = editor.organize(db, author, editor.OrganizeIn(doc_id=doc.id, instruction="整理成步骤"))
    assert answer["assisted"] and "2. 主管" in answer["content_text"]
    assert not {"visibility", "expected_revision", "department_code"}.intersection(answer)
    assert db.scalar(select(func.count(SysFile.id))) == before
    db.refresh(doc)
    assert old == editor.revision(doc) and doc.content_text == _entry().content_text


@pytest.mark.parametrize("raw", [None, "无效模型响应", "[]", '{"title": "交接", "content_text":"主管在 6 日内签字。"}'])
def test_unreliable_ai_falls_back_without_altering_source(db, monkeypatch, raw):
    monkeypatch.setattr(llm, "complete", lambda *a, **kw: raw)
    author = _member(db)
    answer = editor.organize(db, author, editor.OrganizeIn(content_text=_entry().content_text))
    assert not answer["assisted"] and answer["content_text"] == _entry().content_text
    assert answer["summary"] and answer["notice"]


def test_draft_from_instruction_and_no_automatic_save(db, monkeypatch):
    author = _member(db)
    before = db.scalar(select(func.count(KbDocument.id)))
    body = editor.OrganizeIn(instruction="起草一份新员工设备交接流程")
    local = editor.organize(db, author, body)
    assert not local["assisted"] and "待确认" in local["content_text"]
    proposal = {"title": "新员工设备交接流程", "content_text": "## 交接\n核实设备编号后登记领用人并签字。"}
    monkeypatch.setattr(llm, "complete", lambda *a, **kw: json.dumps(proposal))
    draft = editor.organize(db, author, body)
    assert draft["assisted"] and draft["content_text"] == proposal["content_text"]
    assert db.scalar(select(func.count(KbDocument.id))) == before
    monkeypatch.setattr(llm, "complete", lambda *a, **k: pytest.fail("敏感信息不进入模型"))
    secret = editor.organize(db, author, editor.OrganizeIn(content_text="api_key=dummy_value"))
    assert not secret["assisted"]


def test_api_save_reload_and_conflict(client, monkeypatch):
    from sqlalchemy.orm import Session

    from app.core.db import engine, get_db
    from app.core.deps import get_principal
    from app.main import app
    from tests.conftest import data

    with engine.connect() as connection, connection.begin():
        with Session(bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False) as db:
            author = _member(db)
            monkeypatch.setitem(app.dependency_overrides, get_db, lambda: db)
            monkeypatch.setitem(app.dependency_overrides, get_principal, lambda: author)
            base = "/api/v1/kb"
            d = data(client.post(base + "/entries", json=_entry().model_dump()))
            db.expire_all()
            loaded = data(client.get(f"{base}/docs/{d['id']}"))
            assert loaded["revision"] == d["revision"] and loaded["can_write"]
            generated = data(client.post(base + "/organize", json={"doc_id": d["id"], "instruction": "润色"}))
            assert generated["content_text"] == d["content_text"] and not generated["assisted"]
            edited = _entry(content_text="设备盘点，请填写验收底单。", expected_revision=d["revision"]).model_dump()
            path = f"{base}/entries/{d['id']}"
            changed = data(client.put(path, json=edited))
            assert changed["content_text"] == edited["content_text"] and len(changed["versions"]) == 2
            assert client.put(path, json=edited).json()["code"] == 40901
            db.rollback()
            connection.rollback()


def test_department_scope_consistent_in_counts_search_and_chunks(db):
    mine, other, reader = _member(db), _member(db, "CP"), _member(db, "ZB")
    actors = [mine, other, reader]

    def counts(p):
        st = kb.stats(db, p)
        tree = next(row for row in kb.category_tree(db, p) if row["name"] == "制度")
        sub = next(row for row in tree["children"] if row["name"] == "行政制度")
        return [st["total_docs"], st["total_chunks"], tree["count"], sub["count"]]

    initial = [counts(p) for p in actors]
    word = "调拨凭证" + uuid4().hex[:8]
    records = [editor.save(db, p, _entry(department_code=p.dept_code, content_text=word + p.dept_code))
               for p in (mine, other)]
    for p, before, expected in zip(actors, initial, (records[:1], records[1:], records)):
        assert counts(p) == [n + len(expected) for n in before]
        expected_ids = {doc.id for doc in expected}
        assert {r["id"] for r in kb.list_documents(db, keyword=word, viewer=p)} == expected_ids
        assert {d.id for d in records}.intersection(_hits(db, p, word)) == expected_ids
        for doc in records:
            code = doc.visible_depts[0]
            listed = kb.list_documents(db, keyword=word, viewer=p, dept_code=code)
            hits = kb.search(db, word, viewer=p, dept_code=code, limit=50)
            assert {r["id"] for r in listed} == expected_ids.intersection({doc.id})
            assert (doc.id in [r["doc_id"] for r in hits]) == (doc in expected)
            if doc not in expected:
                assert not any(r["count"] for r in kb.category_tree(db, p, dept_code=code))
                with pytest.raises(BizError):
                    kb.document_chunks(db, p, doc.id)
            else:
                assert kb.document_chunks(db, p, doc.id)["chunks"][0]["text"] == word + code


def test_revocation_blocks_both_versions_and_cached_search(db):
    author, peer = _member(db), _member(db)
    doc = editor.save(db, author, _entry())
    first = db.get(SysFile, doc.file_id)
    doc = editor.save(db, author, _entry(content_text="核对到账凭证号码", expected_revision=editor.revision(doc)), doc.id)
    second = db.get(SysFile, doc.file_id)
    assert doc.id in _hits(db, peer, "到账凭证号码")
    for snapshot in (first, second):
        require_file_access(db, peer, snapshot)
    # 当前文档和索引均不变，仅读者转岗，旧版本下载链接也应立即失效。
    peer.user.department = db.scalar(select(SysDepartment).where(SysDepartment.dept_code == "CP"))
    db.flush()
    assert doc.id not in _hits(db, peer, "到账凭证号码")
    assert not editor.can_write(db, peer, doc)
    with pytest.raises(BizError):
        kb.get_doc(db, doc.id, peer)
    for snapshot in (first, second):
        with pytest.raises(BizError) as denied:
            require_file_access(db, peer, snapshot)
        assert denied.value.http_status == 404
    author.user.workbench_enabled = False
    db.flush()
    assert doc.id not in _hits(db, author, "到账凭证号码")
    with pytest.raises(BizError):
        require_file_access(db, author, second)


def test_legacy_roles_require_unique_department_and_keep_original_scope(db):
    from app.services import kb_scope

    finance, outsider, reader = _member(db), _member(db, "CP"), _member(db, "ZB")
    outsider.role_codes = ["CW-01"]
    doc = editor.save(db, finance, _entry())
    doc.visibility, doc.visible_depts, doc.visible_roles = "roles", [], ["CW-01", "CW-02"]
    db.flush()
    assert kb_scope.department_code(db, doc) == "CW"
    assert doc.id in _hits(db, finance, "原账簿标识") and doc.id not in _hits(db, outsider, "原账簿标识")
    assert not editor.can_write(db, outsider, doc)
    for roles in (["CW-01", "CP-01"], ["CW-02", "UNASSIGNED"], [], ["UNKNOWN"]):
        doc.visible_roles = roles
        db.flush()
        assert not kb_scope.department_code(db, doc)
        assert doc.id not in _hits(db, finance, "原账簿标识")
        assert doc.id not in _hits(db, outsider, "原账簿标识")
        assert doc.id in _hits(db, reader, "原账簿标识")
        db.refresh(doc)
        assert doc.visibility == "roles" and doc.visible_roles == roles
