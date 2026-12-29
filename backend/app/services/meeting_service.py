"""Shared meeting library with company, department and selected-member visibility."""
from pathlib import Path

from sqlalchemy import select

from app.core.response import bad_request, forbidden, not_found
from app.core.storage import file_brief, save_bytes
from app.models import MeetingRecord, SysFile


def can_read(p, row):
    if not p.workbench_enabled:
        return False
    if p.is_admin or row.owner_id == p.id or row.visibility == "company":
        return True
    if row.visibility == "selected":
        return p.id in (row.member_ids or [])
    return bool(p.user.department_id and p.user.department_id in (row.department_ids or []))


def get(db, p, meeting_id, *, lock=False):
    stmt = select(MeetingRecord).where(MeetingRecord.id == meeting_id)
    if lock:
        stmt = stmt.with_for_update()
    row = db.scalar(stmt)
    if not row or not can_read(p, row):
        raise not_found("会议记录")
    return row


def view(db, row):
    audio = db.get(SysFile, row.audio_file_id) if row.audio_file_id else None
    return {"id": row.id, "title": row.title, "owner_id": row.owner_id, "started_at": row.started_at,
            "duration_seconds": row.duration_seconds, "source": row.source, "status": row.status,
            "visibility": row.visibility, "department_ids": row.department_ids or [], "member_ids": row.member_ids or [],
            "transcript": row.transcript, "summary": row.summary, "action_items": row.action_items or [],
            "metadata": row.metadata_json or {}, "revision": row.revision,
            "audio": file_brief(audio) if audio else None, "updated_at": row.updated_at}


def listing(db, p, query="", limit=50):
    rows = db.scalars(select(MeetingRecord).order_by(MeetingRecord.started_at.desc().nullslast(), MeetingRecord.id.desc()).limit(500)).all()
    q = query.strip().casefold()
    rows = [row for row in rows if can_read(p, row) and (not q or q in row.title.casefold() or q in row.summary.casefold())]
    return {"items": [view(db, row) for row in rows[:max(1, min(limit, 200))]], "total": len(rows)}


def create(db, p, *, title, started_at=None, duration_seconds=0, visibility="company", department_ids=None,
           member_ids=None, transcript="", summary="", action_items=None, source="workbench", metadata=None):
    if visibility not in {"company", "department", "selected"}:
        raise bad_request("会议可见范围不正确")
    try:
        department_ids = sorted(set(int(x) for x in (department_ids or []) if int(x) > 0))
        member_ids = sorted(set(int(x) for x in (member_ids or []) if int(x) > 0))
    except (TypeError, ValueError):
        raise bad_request("会议共享范围格式不正确") from None
    if visibility == "department" and not department_ids:
        raise bad_request("部门范围会议至少选择一个部门")
    if visibility == "selected" and not member_ids:
        raise bad_request("指定成员会议至少选择一个成员")
    row = MeetingRecord(title=title.strip()[:200], owner_id=p.id, started_at=started_at,
                        duration_seconds=max(0, int(duration_seconds or 0)), source=source[:24],
                        visibility=visibility, department_ids=department_ids, member_ids=member_ids,
                        transcript=transcript or "", summary=summary or "", action_items=action_items or [],
                        metadata_json=metadata or {}, status="ready" if transcript or summary else "draft")
    db.add(row)
    db.flush()
    return row


def update(db, p, meeting_id, *, summary=None, transcript=None, action_items=None, expected_revision=None):
    row = get(db, p, meeting_id, lock=True)
    if row.owner_id != p.id and not p.is_admin:
        raise forbidden("只有会议创建人或管理员可以编辑会议")
    if expected_revision is not None and row.revision != expected_revision:
        raise bad_request("会议内容已变化，请刷新后再保存")
    if summary is not None:
        row.summary = summary[:100000]
    if transcript is not None:
        row.transcript = transcript[:500000]
    if action_items is not None:
        row.action_items = action_items[:200]
    row.revision += 1
    row.status = "ready"
    db.flush()
    return row


def attach_audio(db, p, meeting_id, payload, filename, content_type):
    row = get(db, p, meeting_id, lock=True)
    if row.owner_id != p.id and not p.is_admin:
        raise forbidden("只有会议创建人或管理员可以上传录音")
    if not payload or len(payload) > 200 * 1024 * 1024:
        raise bad_request("录音文件为空或超过 200 MB")
    filename = Path(filename or "meeting-audio").name[:180]
    audio = save_bytes(db, data=payload, filename=filename, category="meeting",
                       key=f"meeting/{row.id}/{filename}", uploader_id=p.id, content_type=content_type)
    row.audio_file_id = audio.id
    row.status = "uploaded"
    row.revision += 1
    db.flush()
    return row
