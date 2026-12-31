"""共享会议库全流程 API：录音分片云存、异步转写、AI 整理、可交互方案白板、人工审核、四模块归档与 Anarlog 同步。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.core.db import get_db
from app.core.deps import get_principal, require_section
from app.core.response import not_found, ok
from app.core.storage import file_path
from app.models import SysDepartment, SysFile, SysUser
from app.services import meeting_anarlog, meeting_archive, meeting_service as service

router = APIRouter(prefix="/meetings", tags=["共享会议库"],
                   dependencies=[Depends(require_section("workspace", "meetings"))])


class MeetingIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    started_at: datetime | None = None
    duration_seconds: int = Field(default=0, ge=0, le=86400)
    visibility: str = "company"
    department_ids: list[int] = Field(default_factory=list, max_length=100)
    member_ids: list[int] = Field(default_factory=list, max_length=500)
    transcript: str = Field(default="", max_length=500000)
    transcript_segments: list[dict] = Field(default_factory=list, max_length=2000)
    summary: str = Field(default="", max_length=100000)
    decisions: list[Any] = Field(default_factory=list, max_length=100)
    risks: list[Any] = Field(default_factory=list, max_length=100)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    action_items: list[dict] = Field(default_factory=list, max_length=200)
    source: str = Field(default="workbench", max_length=24)
    metadata: dict = Field(default_factory=dict)


class MeetingPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    started_at: datetime | None = None
    duration_seconds: int | None = Field(default=None, ge=0, le=86400)
    visibility: str | None = None
    department_ids: list[int] | None = Field(default=None, max_length=100)
    member_ids: list[int] | None = Field(default=None, max_length=500)
    summary: str | None = Field(default=None, max_length=100000)
    executive_conclusion: str | None = Field(default=None, max_length=1000)
    transcript: str | None = Field(default=None, max_length=500000)
    transcript_segments: list[dict] | None = Field(default=None, max_length=2000)
    decisions: list[Any] | None = Field(default=None, max_length=100)
    risks: list[Any] | None = Field(default=None, max_length=100)
    keywords: list[str] | None = Field(default=None, max_length=20)
    action_items: list[dict] | None = Field(default=None, max_length=200)
    whiteboard: dict | None = None
    bookmarks: list[dict] | None = Field(default=None, max_length=200)
    expected_revision: int | None = Field(default=None, ge=1)


class WhiteboardIn(BaseModel):
    whiteboard: dict
    expected_revision: int | None = Field(default=None, ge=1)


class WhiteboardSyncIn(BaseModel):
    reset_layout: bool = False


class ReviewIn(BaseModel):
    action: str = Field(pattern=r"^(submit|approve|reject|reopen)$")
    note: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)


class ArchiveIn(BaseModel):
    targets: list[str] = Field(min_length=1, max_length=4)
    ops_project_id: int | None = None
    ops_school_id: int | None = None
    action_item_ids: list[str] = Field(default_factory=list, max_length=200)
    default_owner_id: int | None = None
    default_due_date: str | None = None
    project_mode: str = "existing"
    biz_project_id: int | None = None
    create_milestones: bool = False
    project_action_ids: list[str] = Field(default_factory=list, max_length=200)
    new_project_name: str | None = Field(default=None, max_length=128)
    new_project_customer: str | None = Field(default=None, max_length=128)
    new_project_line: str = "XY"
    new_project_owner_id: int | None = None
    new_project_is_key: bool = False
    kb_category: str | None = Field(default=None, max_length=64)
    kb_subcategory: str | None = Field(default=None, max_length=64)
    kb_visibility: str | None = Field(default=None, max_length=16)
    kb_visible_depts: list[str] = Field(default_factory=list, max_length=50)
    kb_tags: list[str] = Field(default_factory=list, max_length=10)


class AnarlogSyncLocalIn(BaseModel):
    meeting_ids: list[str] = Field(default_factory=list, max_length=50)
    visibility: str = "company"
    department_ids: list[int] = Field(default_factory=list, max_length=100)
    member_ids: list[int] = Field(default_factory=list, max_length=500)
    auto_analyze: bool = False


class AnarlogImportIn(BaseModel):
    meetings: Any
    visibility: str = "company"
    department_ids: list[int] = Field(default_factory=list, max_length=100)
    member_ids: list[int] = Field(default_factory=list, max_length=500)
    auto_analyze: bool = False


@router.get("")
def listing(
    q: str = "",
    review_status: str = "",
    source: str = "",
    limit: int = 80,
    p=Depends(get_principal),
    db=Depends(get_db),
):
    return ok(service.listing(db, p, q, limit, review_status=review_status, source=source))


@router.get("/options")
def options(p=Depends(get_principal), db=Depends(get_db)):
    return ok({
        "departments": [
            {"id": d.id, "code": d.dept_code, "name": d.name}
            for d in db.scalars(select(SysDepartment).order_by(SysDepartment.sort, SysDepartment.name))
        ],
        "users": [
            {"id": u.id, "name": u.name, "department_id": u.department_id,
             "department": u.department.name if u.department else ""}
            for u in db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.is_deleted.is_(False)).order_by(SysUser.name))
        ],
    })


@router.get("/archive-options")
def archive_options(p=Depends(get_principal), db=Depends(get_db)):
    return ok(meeting_archive.archive_options(db, p))


@router.get("/anarlog/status")
def anarlog_status(p=Depends(get_principal), db=Depends(get_db)):
    return ok(meeting_anarlog.anarlog_status(db, p))


@router.get("/anarlog/local")
def anarlog_local_list(q: str = "", limit: int = 30, p=Depends(get_principal), db=Depends(get_db)):
    return ok(meeting_anarlog.list_local_meetings(db, p, query=q, limit=limit))


@router.post("/anarlog/sync-local")
def anarlog_sync_local(body: AnarlogSyncLocalIn, p=Depends(get_principal), db=Depends(get_db)):
    result = meeting_anarlog.sync_local_meetings(
        db,
        p,
        meeting_ids=body.meeting_ids,
        visibility=body.visibility,
        department_ids=body.department_ids,
        member_ids=body.member_ids,
        auto_analyze=body.auto_analyze,
    )
    db.commit()
    return ok(result)


@router.post("/anarlog/import")
def anarlog_import(body: AnarlogImportIn, p=Depends(get_principal), db=Depends(get_db)):
    result = meeting_anarlog.import_anarlog_payload(
        db,
        p,
        body.meetings,
        visibility=body.visibility,
        department_ids=body.department_ids,
        member_ids=body.member_ids,
        auto_analyze=body.auto_analyze,
    )
    db.commit()
    return ok(result)


@router.post("/anarlog/import-file")
def anarlog_import_file(
    file: UploadFile = File(...),
    visibility: str = Form("company"),
    auto_analyze: bool = Form(False),
    p=Depends(get_principal),
    db=Depends(get_db),
):
    payload = file.file.read(20 * 1024 * 1024 + 1)
    items = meeting_anarlog.parse_anarlog_upload(file.filename or "anarlog.json", payload)
    result = meeting_anarlog.import_anarlog_payload(
        db,
        p,
        items,
        visibility=visibility,
        auto_analyze=auto_analyze,
    )
    db.commit()
    return ok(result)


@router.get("/anarlog/sync-script")
def anarlog_sync_script(p=Depends(get_principal)):
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "sync_anarlog_to_cloud.py"
    if not script_path.is_file():
        raise not_found("同步脚本")
    return PlainTextResponse(
        script_path.read_text(encoding="utf-8"),
        media_type="text/x-python; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="sync_anarlog_to_cloud.py"'},
    )


@router.post("")
def create(body: MeetingIn, p=Depends(get_principal), db=Depends(get_db)):
    row = service.create(db, p, **body.model_dump())
    db.commit()
    return ok(service.view(db, row, p))


@router.get("/{meeting_id}")
def detail(meeting_id: int, p=Depends(get_principal), db=Depends(get_db)):
    return ok(service.view(db, service.get(db, p, meeting_id), p))


@router.patch("/{meeting_id}")
def patch(meeting_id: int, body: MeetingPatch, p=Depends(get_principal), db=Depends(get_db)):
    row = service.update(db, p, meeting_id, **body.model_dump(exclude_unset=True))
    db.commit()
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/audio/chunk")
def upload_audio_chunk(
    meeting_id: int,
    file: UploadFile = File(...),
    session_id: str = Form(...),
    seq: int = Form(...),
    duration_seconds: int = Form(0),
    p=Depends(get_principal),
    db=Depends(get_db),
):
    payload = file.file.read(service.MAX_CHUNK_BYTES + 1)
    res = service.save_audio_chunk(
        db,
        p,
        meeting_id,
        session_id=session_id,
        seq=seq,
        payload=payload,
        content_type=file.content_type or "audio/webm",
        duration_seconds=duration_seconds,
    )
    db.commit()
    return ok(res)


@router.post("/{meeting_id}/audio/finalize")
def finalize_audio(
    meeting_id: int,
    session_id: str = Form(...),
    filename: str = Form("meeting-recording.webm"),
    duration_seconds: int = Form(0),
    auto_analyze: bool = Form(True),
    bookmarks: str = Form("[]"),
    file: UploadFile | None = File(None),
    p=Depends(get_principal),
    db=Depends(get_db),
):
    full_payload = file.file.read(service.MAX_AUDIO_BYTES + 1) if file is not None else None
    try:
        parsed_bookmarks = json.loads(bookmarks or "[]")
        if not isinstance(parsed_bookmarks, list):
            parsed_bookmarks = []
    except ValueError:
        parsed_bookmarks = []
    row, should_run = service.finalize_audio_chunks(
        db,
        p,
        meeting_id,
        session_id=session_id,
        filename=filename or (file.filename if file else "meeting-recording.webm"),
        content_type=(file.content_type if file and file.content_type else "audio/webm"),
        duration_seconds=duration_seconds,
        auto_analyze=auto_analyze,
        full_payload=full_payload,
        bookmarks=parsed_bookmarks,
    )
    db.commit()
    if should_run:
        service.schedule_transcription(row.id, p.id, auto_analyze=auto_analyze)
        db.expire_all()
        row = service.get(db, p, meeting_id)
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/audio")
def audio(
    meeting_id: int,
    file: UploadFile = File(...),
    duration_seconds: int = Form(0),
    auto_analyze: bool = Form(True),
    p=Depends(get_principal),
    db=Depends(get_db),
):
    payload = file.file.read(service.MAX_AUDIO_BYTES + 1)
    row, should_run = service.attach_audio(
        db,
        p,
        meeting_id,
        payload,
        file.filename or "meeting-audio",
        file.content_type or "application/octet-stream",
        duration_seconds=duration_seconds,
        auto_analyze=auto_analyze,
    )
    db.commit()
    if should_run:
        service.schedule_transcription(row.id, p.id, auto_analyze=auto_analyze)
        db.expire_all()
        row = service.get(db, p, meeting_id)
    return ok(service.view(db, row, p))


@router.get("/{meeting_id}/audio/stream")
def stream_audio(meeting_id: int, p=Depends(get_principal), db=Depends(get_db)):
    row = service.get(db, p, meeting_id)
    if not row.audio_file_id:
        raise not_found("会议录音")
    f = db.get(SysFile, row.audio_file_id)
    if not f or not file_path(f).exists():
        raise not_found("会议录音")
    return FileResponse(
        file_path(f),
        media_type=f.content_type or "audio/webm",
        filename=f.filename,
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/{meeting_id}/retranscribe")
def retranscribe(meeting_id: int, auto_analyze: bool = False, p=Depends(get_principal), db=Depends(get_db)):
    row = service.retranscribe(db, p, meeting_id, auto_analyze=auto_analyze)
    db.commit()
    service.schedule_transcription(row.id, p.id, auto_analyze=auto_analyze)
    db.expire_all()
    row = service.get(db, p, meeting_id)
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/analyze")
def analyze(meeting_id: int, p=Depends(get_principal), db=Depends(get_db)):
    row = service.analyze(db, p, meeting_id)
    db.commit()
    return ok(service.view(db, row, p))


@router.put("/{meeting_id}/whiteboard")
def put_whiteboard(meeting_id: int, body: WhiteboardIn, p=Depends(get_principal), db=Depends(get_db)):
    row = service.save_whiteboard(db, p, meeting_id, body.whiteboard, expected_revision=body.expected_revision)
    db.commit()
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/whiteboard/sync")
def post_whiteboard_sync(meeting_id: int, body: WhiteboardSyncIn = WhiteboardSyncIn(), p=Depends(get_principal), db=Depends(get_db)):
    row = service.sync_whiteboard(db, p, meeting_id, reset_layout=body.reset_layout)
    db.commit()
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/review")
def post_review(meeting_id: int, body: ReviewIn, p=Depends(get_principal), db=Depends(get_db)):
    row = service.review(db, p, meeting_id, action=body.action, note=body.note, expected_revision=body.expected_revision)
    db.commit()
    return ok(service.view(db, row, p))


@router.post("/{meeting_id}/archive")
def post_archive(meeting_id: int, body: ArchiveIn, p=Depends(get_principal), db=Depends(get_db)):
    result = meeting_archive.archive_meeting(db, p, meeting_id, body.model_dump())
    db.commit()
    return ok(result)
