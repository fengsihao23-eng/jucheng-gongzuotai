"""Direct upload uses local parsing only, even for scans and protected originals."""
import hashlib
import io
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

import pytest
from sqlalchemy import select

from app.core.deps import build_principal
from app.core.response import BizError
from app.models import KbDocument, SysFile, SysUser
from app.models.ext_operation_audit import AuditChange
from app.services import kb_extract, smart_intake, intake_access
from tests.conftest import data
from tests.test_admin_department_roles import isolated_db  # noqa: F401
from tests.test_kb_imports import _scan_pdf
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


@pytest.mark.parametrize("reason", ["sensitive", "unreadable"])
def test_original_is_owner_only_and_never_an_assistant_file(client, login, isolated_db, reason):
    db = isolated_db
    h = login("songjia")
    name, body = ("投标附件.docx", _tender(private=True)) if reason == "sensitive" else ("扫描.pdf", _scan_pdf(2))
    assert _upload(client, h, name, body, department_code="invalid").status_code == 403
    receipt = data(_upload(client, h, name, body))
    assert receipt["status"] == "private" and receipt["reason"] == reason and not receipt["duplicate"]
    assert data(_upload(client, h, name, body)) == {**receipt, "duplicate": True}
    fid = receipt["id"]
    assert not db.scalar(select(KbDocument.id).where(KbDocument.sha256 == hashlib.sha256(body).hexdigest()))
    entry = next(x for x in data(client.get(PATH + "/private", headers=h))["items"] if x["id"] == fid)
    url = entry["file"]["url"]
    assert entry["title"] == name and entry["size"] == len(body)
    assert client.get(url).status_code == 401
    for who in ("admin", "chenjing", "wujun"):
        other = login(who)
        assert fid not in [x["id"] for x in data(client.get(PATH + "/private", headers=other))["items"]]
        assert client.get(url, headers=other).status_code == 404
    response = client.get(url, headers=h)
    assert response.content == body and "no-store" in response.headers["cache-control"]
    f = db.get(SysFile, fid)
    actor = db.get(SysUser, f.uploader_id)
    with pytest.raises(BizError, match="文件不存在"):
        intake_access.require_file_access(db, build_principal(actor), f)
    audit = db.scalar(select(AuditChange).where(AuditChange.table_name == "sys_file",
                                                AuditChange.after["id"].as_integer() == fid))
    assert audit and not {"filename", "sha256", "storage_key"}.intersection(audit.after)
    actor.preferences = {"company_directory": {"userid": "changed"}}
    db.commit()
    assert client.get(url, headers=h).status_code == 404


def test_invalid_not_reported_as_private(client, login):
    h = login("songjia")
    assert client.get(PATH + "/private").status_code == 401
    assert _upload(client, h, "员工档案.exe", b"invalid").status_code == 400
    assert _upload(client, h, "空文件.md", b"").status_code == 400
    assert _upload(client, h, "损坏.docx", b"broken").status_code == 400
    assert _upload(client, h, "普通.txt", uuid4().hex.encode(), category="unknown").status_code == 400
