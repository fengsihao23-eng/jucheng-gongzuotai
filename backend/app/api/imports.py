"""统一资料导入（全员）：上传 → 自动分流到台账清洗 / 知识库 / 待整理池；整理人（imports:handle）处理待整理池。"""
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.api.kb import _list
from app.core.audit import log_op
from app.core.db import get_db
from app.core.deletion import DeletionIn, verify_deletion
from app.core.deps import Principal, client_ip, get_principal
from app.core.response import bad_request, forbidden, not_found, ok
from app.models import ImportBatch
from app.services import import_service as svc, kb_privacy

router = APIRouter(prefix="/imports", tags=["imports"])
User = Depends(get_principal)


class WecomSearchIn(BaseModel):
    kind: str = Field(default="doc", pattern="^(doc|disk)$")
    keywords: str = Field(min_length=1, max_length=120)
    cursor: str = Field(default="", max_length=4000)
    space: str = Field(default="", max_length=100)


class WecomPreviewIn(BaseModel):
    url: str = Field(default="", max_length=1000)
    source_id: str = Field(default="", max_length=32)
    table_id: str = Field(default="", max_length=200)


class WecomAttachIn(BaseModel):
    source_ids: list[str] = Field(min_length=1, max_length=20)
    destination: Literal["roster", "assistant"]
    session_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")


class WecomConfirmIn(BaseModel):
    source_id: str = Field(min_length=32, max_length=32)
    purpose: str = Field(default="", max_length=255)
    intelligent: bool = False
    auto_import: StrictBool = False


@router.get("/wecom/status")
def wecom_status(p: Principal = User):
    from app.services import wecom_import_service as external
    return ok(external.status(p))


@router.get("/wecom/discover")
def wecom_discover(cursor: str = Query("", max_length=1024), p: Principal = User):
    from app.services import wecom_import_service as external
    return ok(external.discover(p, cursor))


@router.post("/wecom/search")
def wecom_search(body: WecomSearchIn, p: Principal = User):
    """按本人连接搜索资料；结果不等于已授权读取正文。"""
    from app.services import wecom_import_service as external
    return ok(external.search(p, **body.model_dump()))


@router.post("/wecom/preview")
def wecom_preview(body: WecomPreviewIn, background_tasks: BackgroundTasks, p: Principal = User):
    from app.services import wecom_import_service as external
    source = external.start(p, **body.model_dump())
    background_tasks.add_task(external.prepare, p.id, source["id"])
    return ok(external.view(source))


@router.get("/wecom/sources/{source_id}")
def wecom_source(source_id: str, p: Principal = User):
    from app.services import wecom_import_service as external
    return ok(external.get(p, source_id))


@router.get("/wecom/sources")
def wecom_sources(p: Principal = User):
    from app.services import wecom_import_service as external
    return ok(external.list_sources(p))


@router.post("/wecom/attach")
def wecom_attach(body: WecomAttachIn, request: Request, p: Principal = User, db: Session = Depends(get_db)):
    """确认附加本人已预览的企微原件，不通过知识库或公共整理池。"""
    from app.services import wecom_import_service as external
    result = external.attach(db, p, body.source_ids, body.destination, body.session_id)
    log_op(db, p.id, "import.wecom_attach", "wecom_source",
           after={"destination": body.destination, "files": len(body.source_ids)}, ip=client_ip(request))
    db.commit()
    return ok(result)


@router.post("/wecom/confirm")
def wecom_confirm(body: WecomConfirmIn, request: Request, background_tasks: BackgroundTasks,
                  p: Principal = User, db: Session = Depends(get_db)):
    from app.services import intake_agent, wecom_import_service as external
    if body.auto_import:
        if "X-Xiaoju-Business" in request.headers:
            raise forbidden("请本人在企微同步中勾选资料")
        if not body.intelligent:
            raise bad_request("请先开启智能整理")
    elif not p.has_menu("imports"):
        raise forbidden()
    batch, reused = external.confirm(db, p, body.source_id, body.purpose)
    if reused and batch.uploader_id != p.id:
        raise not_found("导入记录")
    if not reused and kb_privacy.protected_batch(batch):
        svc.mark_private(batch)
    elif body.intelligent and not reused:
        batch.route, batch.status = 'agent', 'processing'
        batch.suggestion = {**(batch.suggestion or {}), 'agent_mode': True}
        if body.auto_import:
            intake_agent.request_auto_import(db, p, batch, body.source_id)
    log_op(db, p.id, "import.wecom_capture", "import_batch", batch.id,
           after={"source_id": body.source_id, "reused": reused, "auto_import": body.auto_import}, ip=client_ip(request))
    db.commit()
    external.completed(p, body.source_id, batch.id)
    if not reused and batch.status == "processing":
        background_tasks.add_task(svc.process_many, p.id, [batch.id])
    return ok({**svc.view(db, batch, p), "reused": reused})


def _done(db: Session, p: Principal, b, action: str, request: Request, after: dict | None = None):
    log_op(db, p.id, f"import.{action}", "import_batch", b.id,
           after={"status": b.status, "route": b.route, **(after or {})}, ip=client_ip(request))
    db.commit()
    return svc.view(db, b, p)


@router.post("")
async def upload(request: Request, background_tasks: BackgroundTasks, file: UploadFile = File(...),
                 purpose: str = Form(""), background: bool = Form(False), intelligent: bool = Form(False),
                 ledger_only: bool = Form(False), auto_import: Literal["true", "false"] = Form("false"),
                 p: Principal = User,
                 db: Session = Depends(get_db)):
    """上传一个文件或一个 zip 压缩包（逐个文件建批次）。返回第一份的视图，并附 batches / skipped。"""
    if auto_import == "true":
        if not intelligent:
            raise bad_request("请明确选择智能导入")
        if not p.has_menu("imports") or ledger_only or "X-Xiaoju-Business" in request.headers:
            raise forbidden("仅支持由本人在资料导入页发起智能导入")
    # Starlette spools large uploads to disk. ZIPs stay spooled and are decompressed one file at a time.
    data = file.file if svc.ext_of(file.filename or '') == '.zip' else await file.read(svc.MAX_BYTES + 1)
    r = svc.create_many(db, p, data, file.filename or "upload", purpose or None, deferred=background,
                        intelligent=intelligent or ledger_only, channel="xiaoju" if ledger_only else "web")
    for b in r["batches"]:
        if auto_import == "true" and not kb_privacy.protected_batch(b):
            from app.services import wecom_auto_import
            wecom_auto_import.request_local(p, b)
        info = {"kind": b.kind, "route": b.route, "status": b.status, "archive": r["archive"]}
        if not kb_privacy.protected_batch(b):
            info["filename"] = b.filename
        log_op(db, p.id, "import.upload", "import_batch", b.id, after=info, ip=client_ip(request))
    db.commit()
    views = [svc.view(db, b, p) for b in r["batches"]]
    queued = [b.id for b in r["batches"] if b.status == "processing"]
    if queued:
        # 扫描件/图片自动转后台逐页识别；普通文档仍在上传请求内完成分流。
        background_tasks.add_task(svc.process_many, p.id, queued)
    return ok({**views[0], "batches": views, "skipped": r["skipped"], "archive": r["archive"]})


@router.get('/limits')
def limits(p: Principal = User):
    from app.core.config import settings
    from app.services import pi_bridge
    return ok({'file_bytes':svc.MAX_BYTES,'zip_bytes':settings.import_zip_max_bytes,
               'zip_files':settings.import_zip_max_files,'zip_expanded_bytes':settings.import_zip_max_expanded_bytes,
               'agent_available':pi_bridge.available(),'engine':'pi-coding-agent'})


class DecisionIn(BaseModel):
    version: str = Field(min_length=32, max_length=32)
    approve: bool


class CellChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    row: int = Field(ge=2, le=20000)
    field: str = Field(min_length=1, max_length=50)
    value: str | int | float | None


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    version: str = Field(pattern=r"^[a-f0-9]{32}$")
    mapping: dict[str, str | None] | None = Field(None, max_length=200)
    changes: list[CellChange] = Field(default_factory=list, max_length=1000)


def _revise(db, p, batch_id, body, request):
    from app.services import smart_import_review
    if "X-Xiaoju-Business" in request.headers:
        raise forbidden("请在本人导入核对卡内修改")
    changes = [cell.model_dump() for cell in body.changes]
    if any(len(str(cell["value"])) > 1000 for cell in changes):
        raise bad_request("补充内容过长，请核对原件")
    batch = smart_import_review.revise(db, p, batch_id, body.version, body.mapping, changes)
    db.commit()
    return ok(svc.view(db, batch, p))


def _personal_batch(db, p, batch_id):
    from app.services import wecom_auto_import
    batch = svc._get(db, p, batch_id)
    if batch.uploader_id != p.id or batch.channel != "wecom" or not wecom_auto_import.enabled(batch):
        raise not_found("导入记录")
    return batch


@router.get("/wecom/batches")
def wecom_batches(limit: int = Query(20, ge=1, le=20), p: Principal = User, db: Session = Depends(get_db)):
    from app.services import intake_access, wecom_cli_service as cli
    binding = cli._owned(p.id)["binding_id"]
    query = select(ImportBatch).where(
        ImportBatch.uploader_id == p.id, ImportBatch.channel == "wecom", ImportBatch.status != "withdrawn",
        ImportBatch.suggestion["auto_import"].as_boolean().is_(True),
        ImportBatch.suggestion["_auto_request"]["binding_id"].as_string() == binding,
    ).order_by(ImportBatch.id.desc()).limit(limit)
    items = [svc.view(db, b, p) for b in db.scalars(query) if intake_access.can_view_batch(p, b)]
    return ok({"items": items})


@router.get("/wecom/batches/{batch_id}")
def wecom_batch(batch_id: int, p: Principal = User, db: Session = Depends(get_db)):
    return ok(svc.view(db, _personal_batch(db, p, batch_id), p))


@router.post("/wecom/batches/{batch_id}/revise")
def wecom_revise(batch_id: int, body: RevisionIn, request: Request, p: Principal = User,
                 db: Session = Depends(get_db)):
    _personal_batch(db, p, batch_id)
    return _revise(db, p, batch_id, body, request)


@router.post("/{batch_id}/revise")
def revise(batch_id: int, body: RevisionIn, request: Request, p: Principal = User, db: Session = Depends(get_db)):
    if not p.has_menu("imports"):
        raise forbidden()
    return _revise(db, p, batch_id, body, request)


@router.post("/wecom/batches/{batch_id}/decision")
def wecom_decision(batch_id: int, body: DecisionIn, background_tasks: BackgroundTasks, p: Principal = User,
                   db: Session = Depends(get_db)):
    _personal_batch(db, p, batch_id)
    return decision(batch_id, body, background_tasks, p, db)


@router.post("/wecom/batches/{batch_id}/retry")
def wecom_retry(batch_id: int, request: Request, background_tasks: BackgroundTasks, p: Principal = User,
                db: Session = Depends(get_db)):
    _personal_batch(db, p, batch_id)
    return analyze(batch_id, request, background_tasks, p, db)


@router.post('/{batch_id}/analyze')
def analyze(batch_id: int, request: Request, background_tasks: BackgroundTasks, p: Principal = User,
            db: Session = Depends(get_db)):
    from app.services import intake_agent
    b = intake_agent.start(db,p,batch_id)
    result = _done(db,p,b,'agent_start',request)
    background_tasks.add_task(intake_agent.analyze,batch_id,p.id)
    return ok(result)


@router.post('/{batch_id}/decision')
def decision(batch_id: int, body: DecisionIn, background_tasks: BackgroundTasks, p: Principal = User,
             db: Session = Depends(get_db)):
    from app.services import intake_agent
    b,execute = intake_agent.decide(db,p,batch_id,body.version,body.approve)
    db.commit()
    result = svc.view(db,b,p)
    if execute: background_tasks.add_task(intake_agent.execute_plan,batch_id,p.id,body.version)
    return ok(result)


@router.get("")
def batches(scope: str = Query("mine", pattern="^(mine|pool|all|todo)$"), status: str = "", page: int = Query(1, ge=1),
            page_size: int = Query(20, ge=1, le=100), p: Principal = User, db: Session = Depends(get_db)):
    out = svc.list_batches(db, p, scope, status or None, page, page_size)
    db.commit()  # 同步清洗任务状态
    return ok(out)


@router.get("/{batch_id}")
def batch(batch_id: int, p: Principal = User, db: Session = Depends(get_db)):
    b = svc._get(db, p, batch_id, include_receipt=True)
    db.commit()
    return ok(svc.view(db, b, p))


@router.get("/{batch_id}/text")
def batch_text(batch_id: int, p: Principal = User, db: Session = Depends(get_db)):
    """已抽取/识别出的正文，供上传人和授权整理人核对扫描件转录是否准确。"""
    b = svc._get(db, p, batch_id)
    return ok({"id": b.id, "filename": b.filename, "chars": len(b.content or ""), "text": b.content or "",
               "extract": (b.suggestion or {}).get("extract")})


@router.post("/{batch_id}/confirm-kb")
def confirm_kb(batch_id: int, request: Request, title: str = Body(""), category: str = Body(""),
               subcategory: str = Body(""), tags: list[str] | str | None = Body(None), summary: str = Body(""),
               visibility: str = Body(""), visible_depts: list[str] | str | None = Body(None),
               visible_roles: list[str] | str | None = Body(None), p: Principal = User, db: Session = Depends(get_db)):
    as_list = lambda v: v if isinstance(v, list) else _list(v)  # noqa: E731
    b = svc.confirm_kb(db, p, batch_id, title=title or None, category=category or None,
                       subcategory=subcategory or None, tags=as_list(tags), summary=summary or None,
                       visibility=visibility or None, visible_depts=as_list(visible_depts),
                       visible_roles=as_list(visible_roles))
    return ok(_done(db, p, b, "confirm_kb", request, {"kb_doc_id": b.kb_doc_id}))


@router.post("/{batch_id}/to-clean")
def to_clean(batch_id: int, request: Request, target: str = Body(..., embed=True), p: Principal = User,
             db: Session = Depends(get_db)):
    b = svc.to_clean(db, p, batch_id, target)
    return ok(_done(db, p, b, "to_clean", request, {"target": target, "clean_job_id": b.clean_job_id}))


@router.post("/{batch_id}/to-kb")
def to_kb(batch_id: int, request: Request, background_tasks: BackgroundTasks, p: Principal = User,
          db: Session = Depends(get_db)):
    b, queued = svc.to_kb(db, p, batch_id)
    uploader_id = b.uploader_id
    result = _done(db, p, b, "to_kb", request, {"queued": queued})
    if queued:
        background_tasks.add_task(svc.process_many, uploader_id, [batch_id])
    return ok(result)


@router.post("/{batch_id}/to-pool")
def to_pool(batch_id: int, request: Request, note: str = Body("", embed=True), p: Principal = User,
            db: Session = Depends(get_db)):
    return ok(_done(db, p, svc.to_pool(db, p, batch_id, note), "to_pool", request))


@router.post("/{batch_id}/dismiss")
def dismiss(batch_id: int, request: Request, note: str = Body(..., embed=True), p: Principal = User,
            db: Session = Depends(get_db)):
    return ok(_done(db, p, svc.dismiss(db, p, batch_id, note), "dismiss", request, {"note": note}))


@router.post("/{batch_id}/withdraw")
def withdraw(batch_id: int, body: DeletionIn, request: Request, p: Principal = User, db: Session = Depends(get_db)):
    verify_deletion(db, body)
    b = svc.withdraw(db, p, batch_id)
    return ok(_done(db, p, b, "withdraw", request, {"note": b.note}))


@router.post("/{batch_id}/retry")
def retry(batch_id: int, request: Request, background_tasks: BackgroundTasks, p: Principal = User,
          db: Session = Depends(get_db)):
    b = svc.retry(db, p, batch_id)
    result = _done(db, p, b, "retry", request)
    background_tasks.add_task(svc.process_many, b.uploader_id, [b.id])
    return ok(result)
