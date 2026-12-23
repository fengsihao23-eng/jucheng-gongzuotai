"""Direct upload never calls a model. Originals with uncertain privacy stay outside shared indexes."""
import hashlib
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text

from app.core.response import BizError, bad_request
from app.core.storage import save_bytes, signed_url
from app.models import KbDocument, SysFile
from app.services import kb_extract, kb_privacy, kb_scope, kb_service


def _prefix(p):
    return f"kb-original/{kb_scope.identity(p)}/"


def is_original(f):
    return f.category == "kb" and f.storage_key.startswith("kb-original/")


def can_download(db, p, f):
    return bool(p and p.id == f.uploader_id and f.storage_key.startswith(_prefix(p)) and kb_scope.options(db, p))


def _originals(p):
    return select(SysFile).where(SysFile.category == "kb", SysFile.uploader_id == p.id,
                                 SysFile.storage_key.startswith(_prefix(p)))


def list_originals(db, p):
    if not kb_scope.options(db, p):
        return []
    return [{"id": f.id, "title": f.filename, "created_at": f.created_at, "size": f.size,
             "file": {"filename": f.filename, "url": signed_url(f)}}
            for f in db.scalars(_originals(p).order_by(SysFile.id.desc()))]


def _keep_original(db, p, data, name, reason):
    # Retain the existing login-protected category. No KB document, chunks, review or intake batch.
    digest = hashlib.sha256(data).hexdigest()
    if db.get_bind().dialect.name == "postgresql":
        key = int(hashlib.sha256((_prefix(p) + digest).encode()).hexdigest()[:15], 16)
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    f = db.scalar(_originals(p).where(SysFile.sha256 == digest))
    duplicate = f is not None
    if not f:
        f = save_bytes(db, data=data, filename=name, category="kb", key=_prefix(p) + uuid4().hex,
                       uploader_id=p.id)
    return {"id": f.id, "title": f.filename, "status": "private", "duplicate": duplicate, "reason": reason}


def submit(db, p, data, filename, department_code, category, subcategory):
    dept = kb_scope.select_department(db, p, department_code)
    name = Path((filename or "").replace("\\", "/")).name.strip()
    ext = kb_extract.ext_of(name)
    if not data or ext not in kb_extract.DOC_EXTS | {".xlsx"} or "\x00" in name:
        raise bad_request("请选择非空的 Word、PDF、PPT、Excel 或文本文件")
    if len(name.encode()) > 255 or len(name) > 200:
        raise bad_request("文件名过长，请缩短文件名后再上传")
    if subcategory and not category:
        raise bad_request("请选择文档分类")
    if category:
        kb_service._check_category(db, category, subcategory)
    try:
        doc = kb_service.upload_document(db, p, data=data, filename=name, category=category,
                                         subcategory=subcategory, visibility="dept", visible_depts=[dept],
                                         direct=True)
        duplicate = False
    except kb_privacy.SensitiveDocument:
        return _keep_original(db, p, data, name, "sensitive")
    except kb_extract.LocalTextUnavailable:
        return _keep_original(db, p, data, name, "unreadable")
    except BizError as exc:
        if exc.code != 40901 or not isinstance(exc.data, dict) or not exc.data.get("doc_id"):
            raise
        doc = db.get(KbDocument, exc.data["doc_id"])
        duplicate = True
    return {"id": doc.id, "title": doc.title, "status": doc.status, "duplicate": duplicate}
