"""Direct imports are departmental even for tenders with identity fields and image-only scans."""
import hashlib
import io
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

import pytest
from sqlalchemy import select

from app.core.response import BizError
from app.models import KbDocument, SysFile, SysUser
from app.services import kb_extract, kb_privacy, smart_intake, xiaoju_business
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_kb_imports import _docx, _scan_pdf
from tests.test_kb_upload_quality import _tender

PATH = "/api/v1/kb/direct"


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Direct mode must never use a model")
    monkeypatch.setattr(smart_intake, "describe_document", fail)
    monkeypatch.setattr(kb_extract, "_vision_pages", fail)


def _upload(client, headers, name, body, **fields):
    return client.post(PATH, files={"file": (name, body)}, data=fields, headers=headers)


def test_large_tender_direct_once_and_scoped(client, login, isolated_db):
    db = isolated_db
    user = db.scalar(select(SysUser).where(SysUser.wecom_userid == "songjia"))
    h = login("songjia")
    buf = io.BytesIO(_tender())
    with ZipFile(buf, "a", compression=ZIP_STORED) as archive:
        archive.writestr("word/media/fixture.bin", b"x" * 34_775_000)
    body = buf.getvalue()
    assert round(len(body) / 2**20, 1) == 33.2
    receipt = data(_upload(client, h, "xh投标文件V4.docx", body, visibility="all"))
    assert receipt["status"] == "published" and not receipt["duplicate"]
    doc = db.get(KbDocument, receipt["id"])
    assert doc.title == "xh投标文件V4" and "三年保修" in doc.content_text
    assert doc.visibility == "dept" and doc.visible_depts == [user.dept_code]
    assert client.get(f"/api/v1/kb/docs/{doc.id}", headers=login("chenjing")).status_code == 404
    retry = data(_upload(client, h, "再次投标.docx", body))
    assert retry == {**receipt, "duplicate": True}


def test_direct_checks_review_at_write(client, login, kb_review_enabled):
    result = data(_upload(client, login("songjia"), "规范.txt", uuid4().hex.encode(),
                          category="制度", import_review_enabled="false"))
    assert result["status"] == "pending"


def test_no_category_and_requested_folder(client, login, isolated_db):
    h = login("songjia")
    for opts, cat, sub in [({}, "业务资料", "其他资料"),
                           ({"category": "方案模板", "subcategory": "投标文件"}, "方案模板", "投标文件")]:
        receipt = data(_upload(client, h, "v4.txt", uuid4().hex.encode(), **opts))
        doc = isolated_db.get(KbDocument, receipt["id"])
        assert (doc.category, doc.subcategory) == (cat, sub)


def _assistant(db, userid, operation, *, path=None, query=None):
    uid = db.scalar(select(SysUser.id).where(SysUser.wecom_userid == userid))
    op = xiaoju_business.current_operation(operation, uid)
    payload = {"path": path or {}, "query": query or {}, "files": {}, "body": None}
    return xiaoju_business.invoke(op, payload, uid)[0]


@pytest.mark.parametrize("scan", [False, True], ids=["identity-in-tender", "image-only"])
def test_department_members_and_assistant_read_direct_original(client, login, isolated_db, scan):
    db = isolated_db
    owner, same, other = login("caofang"), login("dengxin"), login("huangqi")
    key = "SYNTHETIC" + uuid4().hex
    number = "11010119900101001X"
    if scan:
        name, body = "现场扫描件 " + key + ".pdf", _scan_pdf(2)
    else:
        name = "合成投标文件.docx"
        body = _docx("法定代表人身份证号码：" + number, "验收编号 " + key)
    assert _upload(client, owner, name, body, department_code="invalid").status_code == 403
    assert _upload(client, other, name, body, department_code="RS").status_code == 403
    receipt = data(_upload(client, owner, name, body, department_code="RS", visibility="all", visible_depts="KF"))
    assert receipt["status"] == "published" and not receipt["duplicate"]
    assert receipt["original_only"] is scan
    assert data(_upload(client, owner, name, body, department_code="RS")) == {**receipt, "duplicate": True}
    did = receipt["id"]
    doc = db.get(KbDocument, did)
    assert doc.visibility == "dept" and doc.visible_depts == ["RS"] and doc.status == "published"
    assert doc.sha256 == hashlib.sha256(body).hexdigest()
    stored = db.get(SysFile, doc.file_id)
    assert stored.category == "kb" and not stored.storage_key.startswith("kb-original/")
    path = f"/api/v1/kb/docs/{did}"
    detail = data(client.get(path, headers=same))
    assert detail["original_only"] is scan and detail["title"] == name.rsplit(".", 1)[0]
    url = detail["file"]["url"]
    assert client.get(url).status_code == 401
    for user in (owner, same):
        response = client.get(url, headers=user)
        assert response.content == body and "no-store" in response.headers["cache-control"]
        hits = data(client.get("/api/v1/kb/search", headers=user, params={"q":key}))
        assert any(row["doc_id"] == did for row in hits["items"])
    result = _assistant(db, "dengxin", "kb.search", query={"q":key})
    assert any(row["doc_id"] == did for row in result["items"])
    current = _assistant(db, "dengxin", "kb.doc", path={"doc_id":str(did)})
    assert current["original_only"] is scan and current["file"]["id"] == doc.file_id
    assert client.get(current["file"]["url"], headers=same).content == body
    if not scan:
        chunks = _assistant(db, "dengxin", "kb.doc_chunks", path={"doc_id":str(did)})
        assert number in current["content_text"] and key in current["content_text"]
        assert number in str(chunks["chunks"])
    for target in (url, path, path + "/chunks"):
        assert client.get(target, headers=other).status_code == 404
    assert not any(row["doc_id"] == did for row in _assistant(db, "huangqi", "kb.search", query={"q":key})["items"])
    with pytest.raises(BizError) as ex:
        _assistant(db, "huangqi", "kb.doc", path={"doc_id":str(did)})
    assert ex.value.code == 40401


def test_direct_exception_does_not_bypass_ai_checks(client, login, isolated_db):
    owner = login("caofang")
    body = _tender(private=True)
    name = "员工信息登记表.docx"
    receipt = data(_upload(client, owner, name, body, department_code="RS"))
    assert receipt["status"] == "published" and not receipt["original_only"]
    assert data(client.get(f"/api/v1/kb/docs/{receipt['id']}", headers=login("dengxin")))["title"] == "员工信息登记表"
    for endpoint in ("suggest", "docs"):
        resp = client.post("/api/v1/kb/" + endpoint, headers=owner, files={"file":("投标附件.docx",body)},
                           data={"category":"方案模板","direct":"true"})
        assert resp.status_code == 400 and resp.json()["message"] == kb_privacy.NOTICE


def test_same_file_is_independent_in_separate_authorized_departments(client, login, isolated_db):
    body = _docx("投标应答文件，合成编号 " + uuid4().hex)
    admin = login("admin")
    def send(code):
        return data(_upload(client, admin, "投标应答.docx", body, department_code=code))
    hr, service = send("RS"), send("KF")
    assert hr["id"] != service["id"] and not hr["duplicate"] and not service["duplicate"]
    for code, receipt in (("RS", hr), ("KF", service)):
        assert send(code) == {**receipt, "duplicate": True}
        doc = isolated_db.get(KbDocument, receipt["id"])
        assert doc.visible_depts == [code] and doc.visibility == "dept"


def test_invalid_and_retired_private_route(client, login):
    h = login("songjia")
    assert client.get(PATH + "/private", headers=h).status_code == 404
    assert _upload(client, h, "员工档案.exe", b"invalid").status_code == 400
    assert _upload(client, h, "空文件.md", b"").status_code == 400
    assert _upload(client, h, "损坏.docx", b"broken").status_code == 400
    assert _upload(client, h, "普通.txt", uuid4().hex.encode(), category="unknown").status_code == 400


def test_sensitive_tender_review_and_department_change_recheck(client, login, isolated_db, kb_review_enabled, monkeypatch):
    from app.services import notify_service

    monkeypatch.setattr(notify_service, "_deliver", lambda *args, **kwargs: None)
    db = isolated_db
    owner, peer, admin = login("caofang"), login("dengxin"), login("admin")
    key = "BID" + uuid4().hex
    body = _docx("投标人身份证号码：11010119900101001X", "技术条件 " + key)
    receipt = data(_upload(client, owner, "授权代表.docx", body, department_code="RS",
                           category="方案模板", import_review_enabled="false"))
    assert receipt["status"] == "pending"
    did = receipt["id"]
    path = f"/api/v1/kb/docs/{did}"
    url = data(client.get(path, headers=owner))["file"]["url"]
    assert client.get(path, headers=peer).status_code == 404
    assert client.get(url, headers=peer).status_code == 404
    assert not any(r["doc_id"] == did for r in _assistant(db, "dengxin", "kb.search", query={"q": key})["items"])
    approved = data(client.post(path + "/review", headers=admin, json={"approve": True}))
    assert approved["status"] == "published" and approved["visible_depts"] == ["RS"]
    assert client.get(url, headers=peer).content == body
    assert key in _assistant(db, "dengxin", "kb.doc", path={"doc_id": str(did)})["content_text"]

    moved = db.scalar(select(SysUser).where(SysUser.wecom_userid == "dengxin"))
    moved.department_id = db.scalar(select(SysUser.department_id).where(SysUser.wecom_userid == "huangqi"))
    db.commit()
    db.expire_all()
    assert client.get(path, headers=peer).status_code == 404
    assert client.get(url, headers=peer).status_code == 404
    with pytest.raises(BizError) as blocked:
        _assistant(db, "dengxin", "kb.doc", path={"doc_id": str(did)})
    assert blocked.value.code == 40401


def test_mixed_pdf_keeps_searchable_pages_when_attachment_is_a_scan(client, login, isolated_db):
    import pymupdf

    key = "BID" + uuid4().hex
    with pymupdf.open(stream=_scan_pdf(), filetype="pdf") as pdf:
        pdf.new_page(pno=0).insert_text((40, 60), "Tender response " + key)
        body = pdf.tobytes()
    h = login("caofang")
    item = data(_upload(client, h, "项目响应.pdf", body))
    doc = isolated_db.get(KbDocument, item["id"])
    assert not item["original_only"] and key in doc.content_text
    assert any(r["doc_id"] == doc.id for r in _assistant(isolated_db, "dengxin", "kb.search", query={"q": key})["items"])
    target = f"/api/v1/kb/docs/{doc.id}"
    moved = client.put(target, headers=login("admin"), json={"visibility": "dept", "visible_depts": ["KF"]})
    assert moved.status_code == 403
    assert client.get(target, headers=login("huangqi")).status_code == 404
