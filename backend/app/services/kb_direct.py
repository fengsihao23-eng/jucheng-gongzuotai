"""Department uploads use local text parsing and the standard knowledge document lifecycle."""
from pathlib import Path

from app.core.response import BizError, bad_request
from app.models import KbDocument
from app.services import kb_extract, kb_scope, kb_service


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
    except BizError as exc:
        if exc.code != 40901 or not isinstance(exc.data, dict) or not exc.data.get("doc_id"):
            raise
        doc = db.get(KbDocument, exc.data["doc_id"])
        duplicate = True
    return {"id": doc.id, "title": doc.title, "status": doc.status, "duplicate": duplicate,
            "original_only": kb_service.original_only(doc)}
