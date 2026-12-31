"""资料原件与清洗任务的服务端访问边界；不能只靠前端隐藏入口。"""
from sqlalchemy import and_, cast, func, or_, select, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased, load_only, object_session

from app.core.response import not_found
from app.models import (CleanJob, ImportBatch, KbChunk, KbDocument, ProdBidCheck,
                        ProdGeneration, SysFile, SysUser)
from app.services import business_record_access, feedback_attachments, kb_privacy

PERFORMANCE_PATHS = tuple(f"report/{kind}/" for kind in business_record_access.PERFORMANCE_SNAPSHOTS)

PROTECTED_FILE_CATEGORIES = {"attendance", "hr_doc", "import", "kb", "clean", "clean_report", "project_finance_source",
                             "general_project_report", "project_team_report", "meeting", feedback_attachments.CATEGORY}
PROJECT_REPORT_PATHS = tuple(f"report/{name}/" for name in ("market_weekly", "market_monthly", "general_weekly",
    "general_monthly", "project_weekly", "weekly_profit", "project_operation", "company_weekly"))


def is_project_report_file(file):
    return file.category in {"general_project_report", "project_team_report"} or file.storage_key.startswith(PROJECT_REPORT_PATHS)


def can_read_references(db, viewer, refs, created_at):
    """缓存正文和引用同时失效。正文重建后旧分块不再可读，旧记录须能唯一追溯至未变更的原文。"""
    from app.services import kb_service
    if not refs:
        return True
    ids = {ref["doc_id"] for ref in refs if ref.get("doc_id")}
    urls = {ref["url"] for ref in refs if not ref.get("doc_id") and ref.get("url")}
    docs = db.scalars(select(KbDocument).where(
        KbDocument.status == "published", or_(KbDocument.id.in_(ids), KbDocument.url.in_(urls))
    ).options(load_only(KbDocument.id, KbDocument.url, KbDocument.title, KbDocument.category, KbDocument.source,
                        KbDocument.status, KbDocument.visibility, KbDocument.visible_depts, KbDocument.visible_roles,
                        KbDocument.uploader_id, KbDocument.updated_at)))
    by_id, by_url = {}, {}
    for d in docs:
        by_id[d.id] = d
        by_url[d.url] = d if d.url not in by_url else None
    chunks = set()
    for ref in refs:
        doc = by_id.get(ref["doc_id"]) if ref.get("doc_id") else by_url.get(ref.get("url"))
        if not doc or not kb_service.can_view(db, viewer, doc) or ref.get("url", doc.url) != doc.url:
            return False
        if ref.get("chunk_id"):
            chunks.add((ref["chunk_id"], doc.id))
        elif not created_at or doc.updated_at > created_at:
            return False
    if chunks:
        current = select(KbChunk.id, KbChunk.doc_id).where(KbChunk.id.in_([i for i, _ in chunks]))
        return chunks == set(db.execute(current))
    return True


def _tender_export(file):
    return file.category == "tender" and file.storage_key.startswith(("tender/check/", "tender/generation/"))


def _can_download_export(db, viewer, file):
    from app.services.tender_service import can_read_result
    _, kind, key, *_ = file.storage_key.split("/")
    if not key.isdecimal() or db is None:
        return False
    model = ProdBidCheck if kind == "check" else ProdGeneration
    result = db.scalar(select(model).where(model.id == int(key)))
    return bool(result and can_read_result(db, viewer, result))


def needs_file_access(file):
    if _tender_export(file):
        # 仅包含通用资料的导出仍可走临时签名。部门知识每次下载都须按当前账号复核。
        return not _can_download_export(object_session(file), None, file)
    return (file.category in PROTECTED_FILE_CATEGORIES or is_project_report_file(file)
            or file.category == "contract" or file.storage_key.startswith(PERFORMANCE_PATHS)
            or file.storage_key.startswith(("report/project_review/", "report/attendance/", "report/hr_analysis/"))
            or (file.category == "report" and file.storage_key.startswith("report/morning/")))


def can_handle_department(p, dept_code):
    return p.is_admin or (p.can("imports:handle") and (
        p.data_scope == "all" or p.data_scope == "dept" and bool(p.dept_code) and p.dept_code == dept_code))


def can_view_batch(p, batch, *, include_receipt=False):
    if (batch.suggestion or {}).get("auto_import"):
        if batch.uploader_id != p.id:
            return False
        if include_receipt:
            return True
        if batch.status == "withdrawn":
            return False
        from app.core.response import BizError
        from app.services.wecom_auto_import import _verify
        try:
            _verify(batch, p, staged=True)
        except BizError:
            return False
    if getattr(batch, "channel", "") == "xiaoju" and (batch.uploader_id != p.id or not p.has_menu("imports")):
        return False
    if kb_privacy.protected_batch(batch):
        return batch.uploader_id == p.id and (batch.status != "withdrawn" or include_receipt)
    eligible = p.is_admin or batch.uploader_id == p.id or (
        can_handle_department(p, batch.dept_code) and (batch.status == "pool" or batch.handler_id == p.id))
    if not eligible or not batch.kb_doc_id:
        return eligible
    from app.services.kb_service import can_view
    db = object_session(batch)
    doc = db.scalar(select(KbDocument).where(KbDocument.id == batch.kb_doc_id)) if db else None
    if include_receipt and not doc and batch.uploader_id == p.id:
        return True
    return bool(doc and can_view(db, p, doc))


def _intake_scope(p):
    if p.is_admin:
        return True
    own = ImportBatch.uploader_id == p.id
    assigned = or_(ImportBatch.status == "pool", ImportBatch.handler_id == p.id)
    if p.can("imports:handle") and p.data_scope == "all":
        return or_(own, assigned)
    if p.can("imports:handle") and p.data_scope == "dept" and p.dept_code:
        return or_(own, and_(assigned, ImportBatch.dept_code == p.dept_code))
    return own


def _sensitive_ids(db, eligible):
    """历史批次没有标志。按候选范围分批核对表头、来源与开头摘要，避免读取整份原文。"""
    b = ImportBatch
    rows = select(b.id, b.filename, b.purpose, b.archive_name, b.route,
                  func.left(b.content, 16000).label("content"),
                  func.left(cast(b.suggestion, String), 16000).label("suggestion"),
                  b.suggestion["sensitive"].as_string().label("marked"),
                  b.suggestion["table_profile"]["columns"].label("columns"),
                  b.suggestion["external_source"]["title"].as_string().label("source_title")
                  ).where(eligible, b.route != "private").execution_options(yield_per=64)
    return [r.id for r in db.execute(rows) if r.marked == "true" or kb_privacy.protected_batch(r)
            or kb_privacy.sensitive(r.columns, r.source_title)]


def batch_conditions(p, db, *, include_receipt=False):
    """先按导入流程圈定候选文档，再应用知识库权限，保证分页、数量、正文与原件一致。"""
    from app.services.kb_service import can_view
    eligible = and_(_intake_scope(p), or_(ImportBatch.uploader_id == p.id,
                    ImportBatch.suggestion["auto_import"].as_boolean().is_not(True)),
                    or_(ImportBatch.channel != "xiaoju",
                    and_(ImportBatch.uploader_id == p.id, p.has_menu("imports"))))
    unlinked = ImportBatch.kb_doc_id.is_(None)
    if not db:
        return False, False
    sensitive_ids = _sensitive_ids(db, eligible)
    linked = select(ImportBatch.kb_doc_id).where(eligible, ImportBatch.kb_doc_id.is_not(None))
    docs = db.scalars(select(KbDocument).where(KbDocument.id.in_(linked)).options(
        load_only(KbDocument.id, KbDocument.uploader_id, KbDocument.status, KbDocument.category, KbDocument.source,
                  KbDocument.visibility, KbDocument.visible_depts, KbDocument.visible_roles)))
    permitted = [doc.id for doc in docs if can_view(db, p, doc)]
    conditions = [unlinked, ImportBatch.kb_doc_id.in_(permitted)]
    if include_receipt:
        conditions.append(and_(ImportBatch.uploader_id == p.id, ~ImportBatch.kb_doc_id.in_(select(KbDocument.id))))
    allowed = and_(eligible, or_(*conditions))
    protected = or_(ImportBatch.route == "private", ImportBatch.id.in_(sensitive_ids))
    return and_(allowed, ~protected), and_(protected, ImportBatch.uploader_id == p.id)


def batch_filter(p, db=None):
    return batch_conditions(p, db if db is not None else object_session(p.user))[0]


def clean_filter(p):
    # 智能导入会从同一原件同时生成知识文档与清洗预览。预览也含原文，须检查来源。
    origin = CleanJob.mapping["import_batch_id"].as_integer()
    batches = batch_filter(p)
    permitted = origin.in_(select(ImportBatch.id).where(batches))
    # 更早版本只保存了 clean_job_id，未在清洗任务中写入批次号。
    hidden_jobs = select(ImportBatch.clean_job_id).where(ImportBatch.clean_job_id.is_not(None), ~batches)
    linked_access = and_(~CleanJob.id.in_(hidden_jobs), CleanJob.mapping["auto_wecom"].as_boolean().is_not(True))
    if p.is_admin:
        return and_(linked_access, or_(origin.is_(None), permitted))
    allowed = [and_(CleanJob.created_by == p.id, or_(origin.is_(None), permitted))]
    if p.can("imports:handle"):
        allowed.append(CleanJob.id.in_(select(ImportBatch.clean_job_id).where(batches)))
        allowed.append(permitted)
        # 自动生成的清洗副本不能成为绕过「未转交原件」隔离的旁路。
        standalone = and_(origin.is_(None), ~CleanJob.id.in_(select(ImportBatch.clean_job_id).where(
            ImportBatch.clean_job_id.is_not(None))))
        if p.data_scope == "all":
            allowed.append(standalone)
        if p.data_scope == "dept" and p.user.department_id:
            allowed.append(and_(standalone, CleanJob.created_by.in_(select(SysUser.id).where(
                SysUser.department_id == p.user.department_id))))
    return and_(linked_access, or_(*allowed))


def get_clean_job(db, p, job_id, *, lock=False):
    query = select(CleanJob).where(CleanJob.id == job_id, clean_filter(p))
    if lock:
        query = query.with_for_update()
    job = db.scalar(query)
    if job is None:
        raise not_found("清洗任务")
    return job


def require_file_access(db, p, file):
    """旧版本原件沿用当前文档权限；撤销共享后旧签名也不能绕过权限。"""
    if _tender_export(file):
        if not p.has_menu("tender") or not _can_download_export(db, p, file):
            raise not_found("文件")
        return
    if not needs_file_access(file):
        return
    if file.category == feedback_attachments.CATEGORY:
        return feedback_attachments.require_access(db, p, file)
    allowed = False
    if file.category == "hr_doc":
        from app.models import HrDocument
        from app.services.hr_doc_service import document_scope
        allowed = p.can("hr:write") and bool(db.scalar(select(HrDocument.id).where(
            HrDocument.file_id == file.id, document_scope(p))))
    elif file.category == "attendance" or file.storage_key.startswith("report/attendance/"):
        from app.services.attendance_service import full_export
        allowed = full_export(p)
        if allowed and file.category == "attendance":
            from app.models import HrAttendanceImport
            allowed = bool(db.scalar(select(HrAttendanceImport.id).where(HrAttendanceImport.file_id == file.id)))
    elif file.storage_key.startswith("report/hr_analysis/"):
        from app.services.hr_service import can_download_analysis
        allowed = can_download_analysis(p)
    elif file.category == "project_finance_source":
        from app.models import FinProjectReport
        from app.services.project_report_service import can_view
        report = db.scalar(select(FinProjectReport).where(FinProjectReport.file_id == file.id))
        allowed = report is not None and can_view(db, p, report)
    elif is_project_report_file(file):
        from app.models import RptReport
        from app.services.market_service import TEAM_SCOPED_REPORT_TYPES, can_read_project_report
        report = db.scalar(select(RptReport).where(RptReport.report_type.in_(TEAM_SCOPED_REPORT_TYPES),
                                                  cast(RptReport.file_ids, JSONB).contains([file.id])))
        allowed = report is not None and can_read_project_report(db, p, report)
    elif file.category == "contract":
        from app.models import BizContract

        allowed = p.has_menu("contracts") and bool(db.scalar(select(BizContract.id).where(
            ~BizContract.is_deleted, business_record_access.contract_scope(BizContract.owner_id, p),
            or_(BizContract.archive_file_id == file.id, "contract/" + BizContract.contract_no == file.storage_key))))
    elif file.storage_key.startswith(PERFORMANCE_PATHS):
        allowed = p.can_view_all_business and (p.has_menu("performance") or p.has_menu("reports"))
    elif file.storage_key.startswith("report/morning/"):
        personal = f"/users/{p.id}/" in file.storage_key
        allowed = p.has_menu("board") and (personal or (p.can_view_all_projects and p.can_view_all_business))
    elif file.storage_key.startswith("report/project_review/"):
        from app.models import BizProjectReview
        from app.services.project_service import get_project
        review = db.scalar(select(BizProjectReview).where(BizProjectReview.file_id == file.id))
        allowed = bool(review and p.has_menu("reviews") and get_project(db, review.project_id, p))
    elif file.category == "meeting":
        from app.models import MeetingRecord
        from app.services import meeting_service
        meeting = db.scalar(select(MeetingRecord).where(MeetingRecord.audio_file_id == file.id))
        allowed = bool(meeting and meeting.status != "deleted" and meeting_service.can_read(p, meeting))
    elif file.category == "kb":
        from app.services.kb_service import can_view
        current_file = aliased(SysFile)
        doc = db.scalar(select(KbDocument).join(current_file, KbDocument.file_id == current_file.id)
                        .where(current_file.storage_key == file.storage_key))
        allowed = bool(doc and can_view(db, p, doc))
    elif file.category == "import":
        batch = db.scalar(select(ImportBatch).where(or_(ImportBatch.file_id == file.id,
            ImportBatch.suggestion["external_source"]["raw_file_id"].as_integer() == file.id)))
        allowed = bool(batch and can_view_batch(p, batch))
        if not allowed and (kb_privacy.protected_batch(batch) or batch and (batch.suggestion or {}).get("auto_import")):
            raise not_found("文件")
        if not allowed and batch and p.has_menu('contracts'):
            if batch.kb_doc_id:
                from app.services.kb_service import can_view
                doc = db.scalar(select(KbDocument).where(KbDocument.id == batch.kb_doc_id))
                if not doc or not can_view(db, p, doc):
                    raise not_found("文件")
            from app.models import BizContract
            from app.services import contract_service
            contract = db.scalar(select(BizContract).where(BizContract.archive_file_id == file.id, BizContract.is_deleted.is_(False)))
            if contract:
                try:
                    contract_service.get_contract(db, contract.id, p)
                    allowed = True
                except Exception:
                    pass
    elif file.category in {"clean", "clean_report"}:
        allowed = bool(db.scalar(select(CleanJob.id).where(
            or_(CleanJob.file_id == file.id, CleanJob.report_file_id == file.id), clean_filter(p))))
        # 原上传人可取回自己委托整理的文件，不因此获得台账导入权限。
        if not allowed:
            allowed = bool(db.scalar(select(ImportBatch.id).join(CleanJob, ImportBatch.clean_job_id == CleanJob.id)
                .where(ImportBatch.uploader_id == p.id, batch_filter(p, db),
                       or_(CleanJob.file_id == file.id, CleanJob.report_file_id == file.id))))
    if not allowed:
        raise not_found("文件")
