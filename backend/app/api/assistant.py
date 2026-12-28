"""小聚：业务执行、文件与回执、重要操作确认，以及公司系统接入。"""
import json
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, Field, SecretStr, StrictBool
from sqlalchemy.orm import Session

from app.core.audit import log_op
from app.core.db import get_db
from app.core.deletion import DeletionIn, verify_deletion
from app.core.deps import Principal, client_ip, get_principal
from app.core.response import BizError, bad_request, conflict, forbidden, not_found, ok
from app.services import assistant_service as service

def assistant_access(p: Principal = Depends(get_principal)):
    from app.services.xiaoju_access import require_access
    require_access(p)


router = APIRouter(prefix="/assistant", tags=["小聚"], dependencies=[Depends(assistant_access)])


@router.get("/voice/status")
def voice_status():
    from app.services import xiaoju_voice as voice
    caps = voice.voice_capabilities()
    return ok({
        **caps,
        "available": voice.available(),
        "max_seconds": voice.MAX_SECONDS,
        "engine": "SenseVoiceSmall · FunAudioLLM / FunASR, Alibaba Group · sherpa-onnx",
    }, headers={"Cache-Control": "no-store"})


@router.get("/vision/status")
def vision_status():
    from app.services import xiaoju_vision as vision
    return ok(vision.vision_status(), headers={"Cache-Control": "no-store"})


@router.post("/voice/transcribe")
def transcribe_voice(file: UploadFile = File(...)):
    from app.services import xiaoju_voice as voice
    try:
        payload = file.file.read(voice.MAX_BYTES + 1)
    finally:
        file.file.close()
    return ok({"text": voice.transcribe(payload)}, headers={"Cache-Control": "private, no-store"})


@router.get("/catalog")
def catalog(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.services.xiaoju_service import runtime_info
    from app.core.config import settings
    import json
    from app.core.security import hash_token
    info = service.catalog(db, p)
    from app.services.wecom_cli_service import status as cli_status
    info["wecom_cli"] = cli_status(p.id)
    if info["wecom_cli"]["available"]:
        next(connector for connector in info["connectors"] if connector["key"] == "wecom")["state_label"] = "CLI 个人连接已配置"
    path = settings.assistant_host_home / ".workbuddy/mcp.json"
    if p.is_admin and p.has_menu("mcp") and settings.assistant_host_access and path.is_file() and path.stat().st_size < 1048576:
        try:
            entry = json.loads(path.read_text()).get("mcpServers", {}).get(settings.mcp_server_name, {})
            token = entry.get("headers", {}).get("Authorization", "")[7:]
            if token and hash_token(token) == p.user.access_token and entry.get("url") == settings.public_base_url.rstrip("/") + "/mcp":
                info["connectors"][0].update(state="installed", state_label="本机已自动配置")
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return ok({**info, "runtime": runtime_info()}, headers={"Cache-Control": "private, no-store"})


class HistoryTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=6000)


class PreviewBody(BaseModel):
    source: Literal["upload", "workspace", "business"]
    id: str = Field(pattern="^[a-f0-9]{32}$")
    path: str = Field(default="", max_length=4096)
    file_id: int | None = Field(default=None, gt=0)
    page: int = Field(default=1, ge=1, le=10000)
    sheet: int = Field(default=0, ge=0, lt=1000)
    row: int | None = Field(default=None, ge=1, le=800000)
    thumbnails: bool = False
    layout: bool | None = None
    file_revision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class ChatBody(BaseModel):
    web_search: bool = False
    business_enabled: StrictBool | None = None
    request_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    message: str = Field(min_length=1, max_length=16000)
    context: list[Literal["workbuddy", "wecom", "lemoncloud"]] = Field(default_factory=list, max_length=3)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=12)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)
    resume_task_id: str | None = None
    reference: PreviewBody | None = None
    current_page: str = Field(default="", max_length=250)
    session_id: str | None = None
    model: str | None = None
    thinking: Literal["off", "minimal", "low", "medium", "high"] | None = None
    action: Literal["prompt", "compact"] = "prompt"
    persona_id: str | None = Field(default=None, max_length=48)
    use_memory: bool = True
    images: list[str] = Field(default_factory=list, max_length=8)


class PingBody(BaseModel):
    model: str | None = Field(default=None, max_length=120)


@router.post("/ping")
def ping_assistant(body: PingBody, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import ping_model
    return ok(ping_model(body.model))


@router.post("/chat")
def chat(body: ChatBody, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.services.xiaoju_departments import roster_request
    if roster_request(body.message, []):
        raise bad_request("请通过小聚对话的员工档案核对单提交资料")
    if body.business_enabled is False or body.web_search:
        raise BizError(50301, "当前模型暂不可用，无法完成本次请求，未调用公司业务或联网检索")
    return ok(service.chat(body.message.strip(), body.context, p, db=db))


@router.post("/tasks")
def create_task(body: ChatBody, request: Request, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from app.services.xiaoju_service import create
    reference = None
    if body.reference:
        if body.reference.source == "business" and body.business_enabled is False:
            raise bad_request("引用业务回执中的原件需打开「公司业务」")
        from app.services.xiaoju_preview import excerpt
        ref = body.reference
        if ref.source == "workspace" and ref.id != body.session_id:
            raise forbidden("只能引用当前对话的工作文件")
        if ref.source == "upload" and ref.id not in body.attachment_ids:
            raise bad_request("请重新选择要引用的附件")
        provenance = {}
        filename, content = _preview_content(ref, request, p, db, provenance=provenance)
        reference = excerpt(filename, content, page=ref.page, sheet=ref.sheet, row=ref.row, user_id=p.id, layout=ref.layout,
                            file_revision=ref.file_revision)
        reference.update(provenance)
    merged_attachments = list(dict.fromkeys([*(body.attachment_ids or []), *(body.images or [])]))[:20]
    return ok(create(body.message, body.context, p.id, history=[turn.model_dump() for turn in body.history],
                     attachment_ids=merged_attachments, resume_task_id=body.resume_task_id, current_page=body.current_page,
                     session_id=body.session_id, model=body.model, thinking=body.thinking, action=body.action, reference=reference, request_id=body.request_id,
                     web_search=body.web_search, business_enabled=body.business_enabled,
                     persona_id=body.persona_id, use_memory=body.use_memory, images=list(body.images or [])))


@router.get("/sessions")
def list_sessions(p: Principal = Depends(get_principal), active: str | None = Query(None, pattern="^[a-f0-9]{32}$")):
    from app.services import xiaoju_sessions as sessions
    return ok(sessions.list_for_user(p.id, active), headers={"Cache-Control": "private, no-store"})


class SessionBody(BaseModel):
    model: str | None = None
    thinking: Literal["off", "minimal", "low", "medium", "high"] | None = None


@router.post("/sessions")
def create_session(body: SessionBody, p: Principal = Depends(get_principal)):
    from app.services import xiaoju_sessions as sessions
    return ok(sessions.view(sessions.create(p.id, model=body.model, thinking=body.thinking), True))


@router.get("/sessions/{session_id}")
def read_session(session_id: str, p: Principal = Depends(get_principal)):
    from app.services import xiaoju_sessions as sessions
    result = sessions.view(sessions.load(p.id, session_id), True)
    if result.get("forked"):
        from app.services.xiaoju_workspace import list_files
        result["workspace_files"] = list_files(p.id, session_id)
    return ok(result, headers={"Cache-Control": "private, no-store"})


@router.patch("/sessions/{session_id}")
def configure_session(session_id: str, body: SessionBody, p: Principal = Depends(get_principal)):
    from app.services import xiaoju_sessions as sessions
    return ok(sessions.configure(p.id, session_id, body.model, body.thinking))


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str, body: DeletionIn, request: Request, p: Principal = Depends(get_principal),
                   db: Session = Depends(get_db)):
    from app.services import xiaoju_sessions as sessions

    verify_deletion(db, body)
    title = sessions.archive(p.id, session_id)
    log_op(db, p.id, "xiaoju.session.delete", "assistant_session", session_id,
           before={"title": title}, after={"archived": True}, ip=client_ip(request))
    db.commit()
    return ok({"deleted": True})


@router.post("/sessions/{session_id}/fork")
def fork_session(session_id: str, p: Principal = Depends(get_principal)):
    from app.services import xiaoju_sessions as sessions
    return ok(sessions.fork(p.id, session_id))


@router.get("/sessions/{session_id}/files")
def download_workspace_file(session_id: str, path: str | None = None, p: Principal = Depends(get_principal)):
    from fastapi.responses import Response
    from urllib.parse import quote
    from app.services.xiaoju_workspace import read_file, list_files
    import mimetypes
    if path is None:
        return ok(list_files(p.id, session_id))
    content, filename = read_file(p.id, session_id, path)
    return Response(content, media_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename), "Cache-Control": "no-store"})


@router.get("/tasks/{task_id}/report")
def export_assistant_report(task_id: str, format: Literal["docx", "xlsx", "pptx", "pdf"], request: Request,
                            p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    from fastapi.responses import Response
    from urllib.parse import quote
    from app.services import xiaoju_office, xiaoju_service, xiaoju_sessions
    task = xiaoju_service.read(task_id, p.id)
    if task.get("shared_read_only"):
        raise forbidden("跨部门资料仅限在线查阅，不支持导出。")
    if task["state"] not in {"succeeded", "partial"} or not task.get("session_id"):
        raise bad_request("本轮尚未生成可导出的回复")
    session = xiaoju_sessions.load(p.id, task["session_id"])
    if format in {"docx", "xlsx"}:
        name, content = xiaoju_office.build(session["title"], format, task["message"], task.get("artifacts", []), include_summary=True)
    else:
        unified = xiaoju_office.generate_unified_office(
            format, session["title"], text=task["message"], artifacts=task.get("artifacts", []),
            user_id=p.id, session_id=task["session_id"], include_summary=True,
        )
        name, content = unified["filename"], unified["content"]
    log_op(db, p.id, "xiaoju.report.export", "assistant_task", task_id, after={"format": format}, ip=client_ip(request))
    db.commit()
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name), "Cache-Control": "private, no-store"})


@router.get("/tasks/{task_id}/stream")
async def stream_task(task_id: str, request: Request):
    import asyncio
    import json
    from fastapi.responses import StreamingResponse
    from app.services.xiaoju_service import _load, _live_path, _path, read, read_live, task_root, TERMINAL
    from app.services import xiaoju_sessions as sessions
    from app.core.db import SessionLocal
    # StreamingResponse 生命周期内不占用数据库连接，避免排队任务耗尽连接池。
    with SessionLocal() as db:
        user_id = get_principal(request, db).id
    initial = await asyncio.to_thread(read, task_id, user_id)
    root = task_root()
    task_file = _path(root, task_id)
    live_file = _live_path(root, task_id)

    def _file_mtime_ns(path) -> int:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return 0

    async def events():
        current = initial
        ticks = 0
        task_mtime_ns = 0
        live_mtime_ns = 0
        mtime = 0.0
        session_id = initial.get("session_id")
        while not await request.is_disconnected():
            try:
                if current is not None:
                    yield "event: task\ndata: " + json.dumps(current, ensure_ascii=False) + "\n\n"
                    if current["state"] in TERMINAL:
                        return
                    mtime = current["updated_at"]
                    session_id = current.get("session_id")
                    task_mtime_ns = _file_mtime_ns(task_file)
                    live_mtime_ns = _file_mtime_ns(live_file)
                    ticks = 0
                    current = None
                await asyncio.sleep(0.25)
                ticks += 1
                # 先看 task.json 与 .live.json 的 mtime_ns：流式文本变化走极轻量 event: delta（零 DB 查询）。
                cur_task_ns = _file_mtime_ns(task_file)
                if cur_task_ns != task_mtime_ns:
                    raw = await asyncio.to_thread(_load, root, task_id)
                    task_mtime_ns = cur_task_ns
                    if raw["updated_at"] != mtime or raw["state"] in TERMINAL:
                        current = await asyncio.to_thread(read, task_id, user_id)
                        continue
                cur_live_ns = _file_mtime_ns(live_file)
                if cur_live_ns and cur_live_ns != live_mtime_ns:
                    live_mtime_ns = cur_live_ns
                    live = await asyncio.to_thread(read_live, root, task_id)
                    if live:
                        yield "event: delta\ndata: " + json.dumps({
                            "id": task_id,
                            "partial_text": live.get("partial_text", ""),
                            "partial_thinking": live.get("partial_thinking", ""),
                            "updated_at": live.get("updated_at"),
                        }, ensure_ascii=False) + "\n\n"
                        continue
                if ticks % 60 == 0:
                    if session_id:
                        await asyncio.to_thread(sessions.load, user_id, session_id)
                    yield ": keepalive\n\n"
            except BizError:
                yield 'event: error\ndata: {"message":"当前任务已不可访问，请新建对话。"}\n\n'
                return
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class SteerBody(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@router.post("/tasks/{task_id}/steer")
def steer_task(task_id: str, body: SteerBody, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import steer
    return ok(steer(task_id, p.id, body.message))


@router.get("/business/capabilities")
def business_capabilities(query: str = Query("", max_length=200), area: str = Query("", max_length=64),
                          offset: int = Query(0, ge=0), limit: int = Query(70, ge=1, le=100),
                          p: Principal = Depends(get_principal)):
    from app.services.xiaoju_business import BusinessExecutor
    return ok(BusinessExecutor(p.id, confirm_writes=True).discover(query, area, offset=offset, limit=limit, browse=True))


@router.post("/business/files")
async def upload_business_file(file: UploadFile = File(...), p: Principal = Depends(get_principal)):
    from app.services import xiaoju_business_state as state
    content = await file.read(state.MAX_FILE + 1)
    return ok(state.upload(p.id, file.filename or "业务文件", content, file.content_type))


@router.get("/business/files/{file_id}")
def download_attachment(file_id: str, request: Request, p: Principal = Depends(get_principal),
                        db: Session = Depends(get_db)):
    from fastapi.responses import FileResponse
    from app.services.xiaoju_business_state import attachment
    meta, target = attachment(file_id, p.id)
    log_op(db, p.id, "xiaoju.file.download", "assistant_attachment", file_id, ip=client_ip(request))
    db.commit()
    return FileResponse(target, filename=meta["filename"], media_type="application/octet-stream",
                        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/files/preview")
def preview_assistant_file(body: PreviewBody, request: Request, p: Principal = Depends(get_principal),
                           db: Session = Depends(get_db)):
    from app.services.xiaoju_preview import preview
    filename, content = _preview_content(body, request, p, db)
    return ok(preview(filename, content, page=body.page, sheet=body.sheet, user_id=p.id, thumbnails=body.thumbnails,
                      layout=body.layout),
              headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


def _preview_content(body: PreviewBody, request: Request, p: Principal, db: Session, *, provenance=None):
    from app.core.storage import file_path
    from app.models import SysFile
    from app.services import xiaoju_business, xiaoju_business_state, xiaoju_workspace, xiaoju_preview
    from app.services.intake_access import require_file_access
    kb_document_id = None
    if body.source == "workspace":
        content, filename = xiaoju_workspace.read_file(p.id, body.id, body.path)
    else:
        if body.source == "upload":
            meta, target = xiaoju_business_state.attachment(body.id, p.id)
            filename = meta["filename"]
        else:
            # 业务文件只能从本人有权访问的回执中选择，且需满足原件的实时权限。
            receipt = xiaoju_business.read_result(body.id, p.id)
            entry = next((f for f in receipt["files"] if body.file_id and f.get("id") == body.file_id), None)
            if not entry:
                raise not_found("回执文件")
            file = db.get(SysFile, body.file_id)
            if not file or entry["filename"] != file.filename:
                raise not_found("文件")
            require_file_access(db, p, file)
            if file.category == "kb":
                # 历史原件与当前版本共用存储键。来源必须来自服务端核验的回执和文档。
                from sqlalchemy import select
                from app.models import KbDocument
                from app.services import kb_receipts
                kb_document_id = db.scalar(select(KbDocument.id).join(
                    SysFile, SysFile.id == KbDocument.file_id).where(SysFile.storage_key == file.storage_key))
                if not kb_document_id or kb_document_id not in kb_receipts.reference_ids(
                        receipt["operation_id"], receipt["data"]):
                    raise not_found("回执文件")
                if provenance is not None:
                    provenance["_kb_document_id"] = kb_document_id
            filename, target = file.filename, file_path(file)
        if not target.is_file():
            raise not_found("文件")
        if target.stat().st_size > xiaoju_preview.MAX_SIZE:
            raise bad_request("超过 50 MB，请下载原文件查看")
        content = target.read_bytes()
    origin = {"doc_id": kb_document_id} if kb_document_id else {"filename": filename}
    log_op(db, p.id, "xiaoju.file.preview", "assistant_" + body.source, body.id,
           after={**origin, "page": body.page, "sheet": body.sheet}, ip=client_ip(request))
    db.commit()
    return filename, content


@router.get("/business/results/{result_id}")
def business_result(result_id: str, full: bool = False, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_business import read_result
    return ok(read_result(result_id, p.id, full=full))


@router.get("/business/actions/{action_id}")
def business_action(action_id: str, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_business import read_action
    return ok(read_action(action_id, p.id))


@router.get("/confirm-link/verify")
def verify_confirm_link(
    session_id: str = Query(..., pattern="^[a-f0-9]{32}$"),
    action_id: str = Query(..., min_length=1, max_length=64),
    exp: int = Query(..., ge=0),
    sig: str = Query(..., min_length=8, max_length=128),
    p: Principal = Depends(get_principal),
):
    """核验企业微信确认卡跳转深链的 HMAC 签名、有效期与当前账号对目标执行单的访问权。"""
    import time as _time
    from app.services import xiaoju_wecom_chat
    from app.services.xiaoju_business import read_action

    if int(exp) < int(_time.time()):
        return ok({"valid": False, "reason": "确认卡跳转链接已过期，但若执行单仍在有效期内，可在下方直接核对。"},
                  headers={"Cache-Control": "private, no-store"})
    sig_ok = xiaoju_wecom_chat.verify_confirmation_sig(
        session_id=session_id,
        action_id=action_id,
        user_id=p.id,
        exp=exp,
        sig=sig,
    )
    if not sig_ok:
        return ok({"valid": False, "reason": "链接签名无效或与当前登录账号不匹配。"},
                  headers={"Cache-Control": "private, no-store"})
    try:
        action = read_action(action_id, p.id)
    except BizError as exc:
        return ok({"valid": False, "reason": exc.message}, headers={"Cache-Control": "private, no-store"})
    return ok({
        "valid": True,
        "action_id": action["id"],
        "task_id": action.get("task_id"),
        "state": action.get("state"),
        "title": action.get("title"),
    }, headers={"Cache-Control": "private, no-store"})


class FeedbackChoice(BaseModel):
    task_id: int = Field(gt=0)


@router.post("/tasks/{task_id}/choose-feedback")
def choose_feedback_task(task_id: str, body: FeedbackChoice, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import choose_feedback
    return ok(choose_feedback(task_id, p.id, body.task_id))


class ActionDecision(BaseModel):
    continue_workflow: bool = False
    approve: bool
    version: int = Field(default=0, ge=0)


class ActionEdits(BaseModel):
    model_config = {"extra": "forbid"}
    version: int = Field(ge=0)
    changes: dict[str, str | int | list[int] | None] = Field(default_factory=dict, max_length=100)
    reopen: bool = False


@router.patch("/business/actions/{action_id}")
def revise_business_action(action_id: str, body: ActionEdits, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_business import revise
    from app.services.xiaoju_service import record_confirmation
    action = revise(action_id, p.id, body.version, body.changes, reopen=body.reopen)
    record_confirmation(action, None, p.id)
    return ok(action)


@router.post("/business/actions/{action_id}/confirm")
def confirm_business_action(action_id: str, body: ActionDecision, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_business import confirm
    from app.services.xiaoju_service import record_confirmation
    result = confirm(action_id, p.id, body.approve, body.version)
    record_confirmation(result["action"], result["result"], p.id)
    if body.approve and body.continue_workflow and (result.get("result") or {}).get("ok"):
        from app.services.xiaoju_service import continue_after_confirmation
        try:
            result["next_task"] = continue_after_confirmation(result["action"], p.id)
        except BizError as exc:
            # 原操作已有回执。后续排队异常不能把已办结的步骤标为失败。
            result["continuation_error"] = exc.message
    return ok(result)


@router.get("/workbuddy-config/{config_id}")
def personal_config(config_id: str, p: Principal = Depends(get_principal)):
    from fastapi.responses import Response
    from app.services.xiaoju_personal import download
    if not p.has_menu("mcp"):
        raise forbidden("当前账号未开通 WorkBuddy 接入")
    import json
    return Response(json.dumps(download(p.id, config_id), ensure_ascii=False, indent=2), media_type="application/octet-stream",
                    headers={"Content-Disposition": 'attachment; filename="mcp.json"', "Cache-Control": "no-store"})


@router.get("/tasks/{task_id}")
def read_task(task_id: str, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import read
    return ok(read(task_id, p.id))


@router.get("/tasks")
def list_tasks(p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import list_for_user
    return ok(list_for_user(p.id))


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, p: Principal = Depends(get_principal)):
    from app.services.xiaoju_service import cancel
    return ok(cancel(task_id, p.id))


def _credential_file(user_id, provider):
    from app.core.config import settings
    return settings.storage_dir.parent / "xiaoju" / "credentials" / str(user_id) / f"{provider}.json"


@router.post("/credentials/import")
async def import_credentials(provider: Literal["wecom", "lemoncloud"] = Form(...), file: UploadFile = File(...),
                             p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if not p.is_admin:
        raise forbidden("仅平台管理员可导入企业接入文件")
    from app.services.xiaoju_tools import import_values, private_write
    content = await file.read(65537)
    try:
        values = import_values(provider, content)
    except (ValueError, UnicodeError):
        raise bad_request("请提供不超过 64KB 的有效 .env 或 JSON 接入文件") from None
    if not values:
        raise bad_request("文件中没有找到该系统的接入字段")
    import_id = uuid4().hex
    private_write(_credential_file(p.id, provider), {**values, "import_id": import_id})
    log_op(db, p.id, "xiaoju.credentials_import", "integration", provider, after={"fields": sorted(values)})
    db.commit()
    return ok({"provider": provider, "fields": sorted(values), "import_id": import_id},
              message="已读取接入文件，请验证连接后保存。", headers={"Cache-Control": "private, no-store"})


class ConfigureBody(BaseModel):
    import_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$")
    values: dict[str, SecretStr] = Field(default_factory=dict, max_length=5)
    save: bool = False


@router.post("/connectors/{provider}/configure")
def configure(provider: Literal["wecom", "lemoncloud"], body: ConfigureBody, request: Request,
              p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if not p.is_admin:
        raise forbidden("仅平台管理员可以配置或检测企业级接入")
    supplied = {}
    if body.import_id:
        path = _credential_file(p.id, provider)
        try:
            with path.open("rb") as file:
                imported = json.loads(file.read(65537))
        except (OSError, ValueError, UnicodeError):
            raise conflict("接入文件不可用，请重新导入。") from None
        if not isinstance(imported, dict) or imported.pop("import_id", None) != body.import_id:
            raise conflict("接入文件已更换，请重新导入后核对。")
        supplied.update(imported)
    supplied.update({key: value.get_secret_value() for key, value in body.values.items()})
    values = service.candidate(provider, supplied)
    result = service.probe(provider, values)
    saved = False
    if body.save and result["ok"]:
        from app.core.integration_config import save
        try:
            save(values, provider, "live" if provider == "wecom" else "mock")
        except (OSError, ValueError, TypeError):
            raise BizError(50001, "连接验证通过，但服务器无法保存凭证文件，请检查持久化目录权限。配置未启用。") from None
        saved = True
        result["activated"] = provider == "wecom"
        if provider == "wecom":
            result["message"] = "公司应用已验证并保存，可继续预览员工通讯录；网页登录及消息回调按需配置。"
        else:
            result["message"] = "已验证并保存柠檬云应用凭证。账套同步接口尚待联调，生产环境可使用凭证文件导入。"
    # 只记录工具名称、结果和字段名；不记录凭证、聊天或第三方原始响应。
    log_op(db, p.id, "assistant.configure" if saved else "assistant.test", "integration", provider,
           after={"ok": result["ok"], "saved": saved, "activated": result["activated"], "fields": sorted(supplied)},
           ip=client_ip(request))
    db.commit()
    return ok({**result, "saved": saved})
