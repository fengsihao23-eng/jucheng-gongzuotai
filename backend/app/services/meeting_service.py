"""Shared meeting library with company, department and selected-member visibility."""
from pathlib import Path
import json
import subprocess

from sqlalchemy import select

from app.core.response import bad_request, forbidden, not_found
from app.core.storage import file_brief, save_bytes
from app.models import MeetingRecord, SysFile


def _transcribe_audio(payload: bytes) -> tuple[str, str]:
    """Convert common browser recordings to PCM and transcribe in bounded chunks."""
    from app.services import xiaoju_voice as voice
    if not voice.available():
        return "", "本机语音模型不可用"
    try:
        proc = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
                                 "-f", "s16le", "-ac", "1", "-ar", str(voice.SAMPLE_RATE), "pipe:1"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        raw, err = proc.communicate(payload, timeout=1800)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except Exception:
            pass
        return "", "录音转码超时或 ffmpeg 不可用"
    if proc.returncode != 0 or not raw:
        return "", (err or b"audio conversion failed").decode("utf-8", errors="replace")[:300]
    chunk_bytes = voice.SAMPLE_RATE * 2 * 60
    parts = []
    for offset in range(0, len(raw), chunk_bytes):
        chunk = raw[offset:offset + chunk_bytes]
        if len(chunk) < voice.SAMPLE_RATE * 2 // 5:
            continue
        try:
            text = voice._speech(chunk).strip()
        except Exception:
            text = ""
        if text:
            parts.append(text)
    return voice._join_segments(parts), ""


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
    rows = [row for row in rows if row.status != "deleted" and can_read(p, row) and (not q or q in row.title.casefold() or q in row.summary.casefold())]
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
    transcript, error = _transcribe_audio(payload)
    if transcript:
        row.transcript = transcript[:500000]
        row.status = "transcribed"
        row.metadata_json = {**(row.metadata_json or {}), "transcription": {"status": "ready"}}
    else:
        row.status = "uploaded"
        row.metadata_json = {**(row.metadata_json or {}), "transcription": {"status": "pending", "message": error}}
    row.revision += 1
    db.flush()
    return row


def analyze(db, p, meeting_id):
    row = get(db, p, meeting_id, lock=True)
    if not row.transcript.strip() and not row.summary.strip():
        raise bad_request("请先上传录音或填写转写正文，再进行 AI 整理")
    from app.integration import llm
    if not llm.enabled():
        raise bad_request("当前工作台尚未配置可用的 AI 模型")
    prompt = json.dumps({"title": row.title, "transcript": row.transcript[:500000],
                         "existing_summary": row.summary[:100000]}, ensure_ascii=False)
    system = ("你是企业会议分析助手。只基于提供的会议内容，输出 JSON 对象。"
              "字段必须包含 summary（结构化中文摘要，包含背景、结论和关键讨论）、"
              "decisions（字符串数组）、action_items（对象数组，每项含 title、owner、due_date、priority）、"
              "risks（字符串数组）、keywords（字符串数组）。不要编造不存在的负责人、日期或结论，未知留空。")
    raw = llm.complete(system, prompt, temperature=0.1, max_tokens=6000, timeout_seconds=90, json_mode=True)
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        raise bad_request("AI 返回格式无法解析，请稍后重试") from None
    if not isinstance(parsed, dict):
        raise bad_request("AI 返回格式无法解析，请稍后重试")
    row.summary = str(parsed.get("summary") or row.summary).strip()[:100000]
    items = parsed.get("action_items") if isinstance(parsed.get("action_items"), list) else []
    row.action_items = [item for item in items if isinstance(item, dict)][:200]
    row.metadata_json = {**(row.metadata_json or {}), "ai_analysis": {
        "decisions": parsed.get("decisions") if isinstance(parsed.get("decisions"), list) else [],
        "risks": parsed.get("risks") if isinstance(parsed.get("risks"), list) else [],
        "keywords": parsed.get("keywords") if isinstance(parsed.get("keywords"), list) else [],
    }}
    row.status, row.revision = "ready", row.revision + 1
    db.flush()
    return row
