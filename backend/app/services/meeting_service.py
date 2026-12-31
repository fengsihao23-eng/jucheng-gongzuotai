"""共享会议库核心服务：云端分片录音、长录音高稳定异步转写、AI 结构化分析、方案白板联动、人工审核闭环。"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select

from app.core.audit import log_op
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import build_principal
from app.core.response import bad_request, forbidden, not_found
from app.core.storage import file_brief, file_path, save_bytes
from app.core.timeutil import utcnow
from app.models import MeetingRecord, SysFile, SysUser
from app.services import meeting_whiteboard as wb_service

log = logging.getLogger("meetings")

MAX_AUDIO_BYTES = 400 * 1024 * 1024  # 支持 4+ 小时会议录音
MAX_CHUNK_BYTES = 20 * 1024 * 1024
MAX_CHUNKS_PER_SESSION = 2000
LONG_TRANSCRIPT_CHUNK_CHARS = 24000
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

VALID_VISIBILITY = {"company", "department", "selected"}
VALID_REVIEW_STATUS = {"draft", "processing", "pending_review", "approved", "rejected", "archived"}

_TRANSCRIBE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="meeting-asr")
_ACTIVE_JOBS_LOCK = threading.Lock()
_ACTIVE_JOBS: set[int] = set()


def _format_ts(seconds: float) -> str:
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def format_segments_transcript(segments: list[dict]) -> str:
    lines: list[str] = []
    for seg in segments:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        ts = _format_ts(float(seg.get("start") or 0))
        speaker = str(seg.get("speaker") or "").strip()
        prefix = f"[{ts}] {speaker}：" if speaker else f"[{ts}] "
        lines.append(f"{prefix}{text}")
    return "\n".join(lines)


def probe_audio_duration(path: Path) -> int:
    """使用 ffprobe 精确探测音频/视频时长（秒）。"""
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            val = float((proc.stdout or b"").decode("utf-8", errors="replace").strip() or 0)
            if val > 0:
                return max(1, int(round(val)))
    except Exception:
        pass
    return 0


def _transcribe_audio_file(
    audio_file_path: Path,
    *,
    total_seconds_hint: int = 0,
    on_progress: Callable[[int, float, int, int], None] | None = None,
) -> tuple[str, list[dict], int, str]:
    """流式解码并分段转写任意时长音频文件：内存恒定、带精确时间轴与业务热词纠偏。"""
    from app.services import xiaoju_voice as voice

    if not audio_file_path.is_file():
        return "", [], total_seconds_hint, "云端录音文件不存在"
    total_seconds = probe_audio_duration(audio_file_path) or max(0, int(total_seconds_hint or 0))
    if not voice.available():
        return "", [], total_seconds, "语音识别模型未就绪"

    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-i", str(audio_file_path),
        "-vn", "-f", "s16le", "-ac", "1", "-ar", str(voice.SAMPLE_RATE),
        "pipe:1",
    ]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError:
        return "", [], total_seconds, "ffmpeg 不可用，无法解码录音"

    bytes_per_sec = voice.SAMPLE_RATE * 2
    window_seconds = 40
    window_bytes = bytes_per_sec * window_seconds
    min_chunk_bytes = bytes_per_sec // 4

    segments: list[dict] = []
    processed_bytes = 0
    buf = bytearray()
    last_report = 0.0

    def _decode_chunk(raw_pcm: bytes, offset_sec: float) -> None:
        if len(raw_pcm) < min_chunk_bytes:
            return
        dur_sec = len(raw_pcm) / bytes_per_sec
        acquired = voice._slot.acquire(timeout=30)
        if not acquired:
            return
        try:
            text = voice._speech(raw_pcm).strip()
        except Exception:
            text = ""
        finally:
            voice._slot.release()
        text = voice.apply_hotword_corrections(text).strip()
        if text:
            segments.append({
                "id": f"seg-{len(segments) + 1}",
                "start": round(offset_sec, 1),
                "end": round(offset_sec + dur_sec, 1),
                "speaker": "",
                "text": text,
            })

    try:
        assert proc.stdout is not None
        while True:
            piece = proc.stdout.read(65536)
            if piece:
                buf.extend(piece)
            if len(buf) >= window_bytes or (not piece and buf):
                take = window_bytes if len(buf) >= window_bytes else (len(buf) - (len(buf) % 2))
                if take >= min_chunk_bytes:
                    chunk = bytes(buf[:take])
                    del buf[:take]
                    offset_sec = processed_bytes / bytes_per_sec
                    processed_bytes += take
                    _decode_chunk(chunk, offset_sec)
                    processed_sec = processed_bytes / bytes_per_sec
                    now_ts = time.monotonic()
                    if on_progress and (now_ts - last_report >= 2.0 or not piece):
                        last_report = now_ts
                        if total_seconds > 0:
                            pct = min(98, max(5, int(processed_sec / total_seconds * 100)))
                        else:
                            pct = min(95, 10 + len(segments) * 8)
                        on_progress(pct, processed_sec, total_seconds, len(segments))
                else:
                    del buf[:]
            if not piece:
                break
        _, err = proc.communicate(timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
        except Exception:
            pass
        return "", [], total_seconds, "长录音转码超时，请尝试重新转写"

    if proc.returncode != 0 and not segments:
        msg = (err or b"audio conversion failed").decode("utf-8", errors="replace").strip()[:300]
        return "", [], total_seconds, f"音频解码失败：{msg}"

    final_duration = total_seconds or int(round(processed_bytes / bytes_per_sec))
    transcript_text = format_segments_transcript(segments)
    if not transcript_text:
        return "", [], final_duration, "未在录音中识别到清晰语音，可检查麦克风或手动补充转写"
    return transcript_text, segments, final_duration, ""


def can_read(p, row: MeetingRecord) -> bool:
    if not p.has_section("workspace", "meetings"):
        return False
    if p.is_admin or row.owner_id == p.id or row.visibility == "company":
        return True
    if row.visibility == "selected":
        return p.id in (row.member_ids or [])
    return bool(p.user.department_id and p.user.department_id in (row.department_ids or []))


def can_edit(p, row: MeetingRecord) -> bool:
    if not p.has_section("workspace", "meetings"):
        return False
    return bool(p.is_admin or row.owner_id == p.id)


def can_review(p, row: MeetingRecord) -> bool:
    if not p.has_section("workspace", "meetings"):
        return False
    return bool(p.is_admin or row.owner_id == p.id or row.reviewer_id == p.id)


def _user_name_map(db) -> dict[str, int]:
    rows = db.execute(
        select(SysUser.id, SysUser.name).where(SysUser.status == 1, SysUser.is_deleted.is_(False))
    ).all()
    return {name.strip(): uid for uid, name in rows if name and name.strip()}


def get(db, p, meeting_id: int, *, lock: bool = False) -> MeetingRecord:
    stmt = select(MeetingRecord).where(MeetingRecord.id == meeting_id)
    if lock:
        stmt = stmt.with_for_update(of=MeetingRecord)
    row = db.scalar(stmt)
    if not row or row.status == "deleted" or not can_read(p, row):
        raise not_found("会议记录")
    return row


def _chunk_dir(meeting_id: int, session_id: str) -> Path:
    if not SESSION_ID_RE.match(session_id or ""):
        raise bad_request("录音会话标识格式不正确")
    return settings.storage_dir / "meeting_chunks" / str(meeting_id) / session_id


def view(db, row: MeetingRecord, p=None) -> dict:
    audio = db.get(SysFile, row.audio_file_id) if row.audio_file_id else None
    meta = dict(row.metadata_json or {})
    ai = meta.get("ai_analysis") if isinstance(meta.get("ai_analysis"), dict) else {}
    decisions = wb_service.normalize_decisions(row.decisions or ai.get("decisions"))
    risks = wb_service.normalize_risks(row.risks or ai.get("risks"))
    keywords = list(row.keywords or ai.get("keywords") or [])
    actions = wb_service.normalize_action_items(row.action_items)
    segments = wb_service.normalize_segments(row.transcript_segments)
    whiteboard = row.whiteboard if (isinstance(row.whiteboard, dict) and row.whiteboard.get("nodes")) else {}
    review_status = row.review_status or ("approved" if row.status == "approved" else ("pending_review" if row.summary else "draft"))

    # 检查是否存在未合并的云端录音分片草稿
    rec_session = meta.get("recording_session") if isinstance(meta.get("recording_session"), dict) else None
    if rec_session and rec_session.get("session_id"):
        try:
            cdir = _chunk_dir(row.id, str(rec_session["session_id"]))
            if not cdir.exists() or not any(cdir.glob("*.chunk")):
                rec_session = None
        except Exception:
            rec_session = None

    audio_info = None
    if audio:
        audio_info = {
            **file_brief(audio),
            "stream_url": f"/api/v1/meetings/{row.id}/audio/stream",
        }

    return {
        "id": row.id,
        "title": row.title,
        "owner_id": row.owner_id,
        "owner_name": row.owner.name if row.owner else "",
        "started_at": row.started_at,
        "duration_seconds": row.duration_seconds or 0,
        "source": row.source,
        "status": row.status,
        "review_status": review_status,
        "reviewer_id": row.reviewer_id,
        "reviewer_name": row.reviewer.name if row.reviewer else "",
        "reviewed_at": row.reviewed_at,
        "review_note": row.review_note or "",
        "review_logs": list(row.review_logs or []),
        "visibility": row.visibility,
        "department_ids": list(row.department_ids or []),
        "member_ids": list(row.member_ids or []),
        "transcript": row.transcript or "",
        "transcript_segments": segments,
        "summary": row.summary or "",
        "executive_conclusion": str(ai.get("executive_conclusion") or "").strip(),
        "insights": list(ai.get("insights") or []),
        "input_highlights": list(ai.get("input_highlights") or []),
        "decisions": decisions,
        "risks": risks,
        "keywords": keywords,
        "action_items": actions,
        "whiteboard": whiteboard,
        "archive_records": list(row.archive_records or []),
        "external_key": row.external_key,
        "metadata": meta,
        "transcription": meta.get("transcription") or {"status": "idle", "progress": 0},
        "recording_session": rec_session,
        "revision": row.revision,
        "audio": audio_info,
        "can_edit": can_edit(p, row) if p else False,
        "can_review": can_review(p, row) if p else False,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def listing(db, p, query: str = "", limit: int = 50, *, review_status: str = "", source: str = "") -> dict:
    rows = db.scalars(
        select(MeetingRecord)
        .order_by(MeetingRecord.started_at.desc().nullslast(), MeetingRecord.id.desc())
        .limit(500)
    ).all()
    readable = [row for row in rows if row.status != "deleted" and can_read(p, row)]

    stats = {
        "total": len(readable),
        "draft": 0,
        "processing": 0,
        "pending_review": 0,
        "approved": 0,
        "rejected": 0,
        "archived": 0,
        "anarlog": 0,
    }
    for row in readable:
        rs = row.review_status or "draft"
        if rs in stats:
            stats[rs] += 1
        if str(row.source or "").startswith("anarlog"):
            stats["anarlog"] += 1

    q = query.strip().casefold()
    rs_filter = review_status.strip().lower()
    src_filter = source.strip().lower()

    filtered = []
    for row in readable:
        if rs_filter and (row.review_status or "draft") != rs_filter:
            continue
        if src_filter:
            if src_filter == "anarlog" and not str(row.source or "").startswith("anarlog"):
                continue
            if src_filter != "anarlog" and (row.source or "") != src_filter:
                continue
        if q:
            hay = " ".join([
                row.title or "",
                row.summary or "",
                " ".join(str(k) for k in (row.keywords or [])),
                (row.owner.name if row.owner else ""),
            ]).casefold()
            if q not in hay:
                continue
        filtered.append(row)

    return {
        "items": [view(db, row, p) for row in filtered[:max(1, min(limit, 200))]],
        "total": len(filtered),
        "stats": stats,
    }


def _validate_visibility(visibility: str, department_ids, member_ids) -> tuple[str, list[int], list[int]]:
    if visibility not in VALID_VISIBILITY:
        raise bad_request("会议可见范围不正确")
    try:
        dep_ids = sorted(set(int(x) for x in (department_ids or []) if int(x) > 0))
        mem_ids = sorted(set(int(x) for x in (member_ids or []) if int(x) > 0))
    except (TypeError, ValueError):
        raise bad_request("会议共享范围格式不正确") from None
    if visibility == "department" and not dep_ids:
        raise bad_request("部门范围会议至少选择一个部门")
    if visibility == "selected" and not mem_ids:
        raise bad_request("指定成员会议至少选择一个成员")
    return visibility, dep_ids, mem_ids


def create(
    db,
    p,
    *,
    title: str,
    started_at=None,
    duration_seconds: int = 0,
    visibility: str = "company",
    department_ids=None,
    member_ids=None,
    transcript: str = "",
    transcript_segments=None,
    summary: str = "",
    decisions=None,
    risks=None,
    keywords=None,
    action_items=None,
    source: str = "workbench",
    metadata: dict | None = None,
    external_key: str | None = None,
) -> MeetingRecord:
    vis, dep_ids, mem_ids = _validate_visibility(visibility, department_ids, member_ids)
    lookup = _user_name_map(db)
    norm_segments = wb_service.normalize_segments(transcript_segments)
    final_transcript = (transcript or "").strip() or format_segments_transcript(norm_segments)
    norm_decisions = wb_service.normalize_decisions(decisions)
    norm_risks = wb_service.normalize_risks(risks)
    norm_actions = wb_service.normalize_action_items(action_items, lookup)
    norm_keywords = [str(k).strip()[:40] for k in (keywords or []) if str(k).strip()][:20]
    has_content = bool(final_transcript or (summary or "").strip() or norm_decisions or norm_actions)

    row = MeetingRecord(
        title=(title or "").strip()[:200] or "未命名会议",
        owner_id=p.id,
        started_at=started_at or utcnow(),
        duration_seconds=max(0, int(duration_seconds or 0)),
        source=(source or "workbench")[:24],
        visibility=vis,
        department_ids=dep_ids,
        member_ids=mem_ids,
        transcript=final_transcript[:500000],
        transcript_segments=norm_segments,
        summary=(summary or "")[:100000],
        decisions=norm_decisions,
        risks=norm_risks,
        keywords=norm_keywords,
        action_items=norm_actions,
        metadata_json=dict(metadata or {}),
        external_key=external_key[:128] if external_key else None,
        status="ready" if has_content else "draft",
        review_status="pending_review" if (summary or "").strip() else "draft",
        review_logs=[],
        archive_records=[],
        whiteboard={},
    )
    if has_content:
        row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=False, actor_id=p.id)
    db.add(row)
    db.flush()
    log_op(db, p.id, "meeting.create", "meeting_record", row.id, after={"title": row.title, "source": row.source})
    return row


def update(
    db,
    p,
    meeting_id: int,
    *,
    title: str | None = None,
    started_at=None,
    duration_seconds: int | None = None,
    visibility: str | None = None,
    department_ids=None,
    member_ids=None,
    summary: str | None = None,
    executive_conclusion: str | None = None,
    transcript: str | None = None,
    transcript_segments=None,
    decisions=None,
    risks=None,
    keywords=None,
    action_items=None,
    whiteboard: dict | None = None,
    bookmarks=None,
    expected_revision: int | None = None,
) -> MeetingRecord:
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以编辑会议")
    if expected_revision is not None and row.revision != expected_revision:
        raise bad_request("会议内容已变化，请刷新后再保存")

    lookup = _user_name_map(db)
    meta = dict(row.metadata_json or {})
    structured_changed = False

    if title is not None and title.strip():
        row.title = title.strip()[:200]
    if started_at is not None:
        row.started_at = started_at
    if duration_seconds is not None:
        row.duration_seconds = max(0, int(duration_seconds))
    if visibility is not None or department_ids is not None or member_ids is not None:
        vis, dep_ids, mem_ids = _validate_visibility(
            visibility or row.visibility,
            row.department_ids if department_ids is None else department_ids,
            row.member_ids if member_ids is None else member_ids,
        )
        row.visibility, row.department_ids, row.member_ids = vis, dep_ids, mem_ids

    if transcript_segments is not None:
        row.transcript_segments = wb_service.normalize_segments(transcript_segments)
        if transcript is None:
            row.transcript = format_segments_transcript(row.transcript_segments)[:500000]
        structured_changed = True
    if transcript is not None:
        row.transcript = transcript[:500000]
        structured_changed = True
    if summary is not None:
        row.summary = summary[:100000]
        structured_changed = True
    if executive_conclusion is not None:
        ai = dict(meta.get("ai_analysis") or {})
        ai["executive_conclusion"] = executive_conclusion.strip()[:1000]
        meta["ai_analysis"] = ai
        structured_changed = True
    if bookmarks is not None and isinstance(bookmarks, list):
        meta["bookmarks"] = bookmarks[:200]
        structured_changed = True
    if keywords is not None:
        row.keywords = [str(k).strip()[:40] for k in keywords if str(k).strip()][:20]
    if decisions is not None:
        row.decisions = wb_service.normalize_decisions(decisions)
        structured_changed = True
    if risks is not None:
        row.risks = wb_service.normalize_risks(risks)
        structured_changed = True
    if action_items is not None:
        row.action_items = wb_service.normalize_action_items(action_items, lookup)
        structured_changed = True

    row.metadata_json = meta

    # 双向联动：如果直接保存白板，则同步白板修改回会议结构化决策/风险/行动项；
    # 否则若结构化内容变化且白板已有节点，同步更新白板对应节点。
    if whiteboard is not None:
        wb_service.sync_whiteboard_to_meeting(row, whiteboard, user_lookup=lookup, actor_id=p.id)
    elif structured_changed and isinstance(row.whiteboard, dict) and row.whiteboard.get("nodes"):
        row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=True, actor_id=p.id)

    if row.review_status == "rejected":
        row.review_status = "pending_review"
    row.revision += 1
    if row.status == "draft" and (row.transcript or row.summary):
        row.status = "ready"
    db.flush()
    return row


def save_whiteboard(db, p, meeting_id: int, whiteboard: dict, *, expected_revision: int | None = None) -> MeetingRecord:
    return update(db, p, meeting_id, whiteboard=whiteboard, expected_revision=expected_revision)


def sync_whiteboard(db, p, meeting_id: int, *, reset_layout: bool = False) -> MeetingRecord:
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以重建方案白板")
    row.whiteboard = wb_service.build_whiteboard_from_meeting(
        row,
        preserve_positions=not reset_layout,
        preserve_custom=not reset_layout,
        actor_id=p.id,
    )
    row.revision += 1
    db.flush()
    return row


def save_audio_chunk(
    db,
    p,
    meeting_id: int,
    *,
    session_id: str,
    seq: int,
    payload: bytes,
    content_type: str = "audio/webm",
    duration_seconds: int = 0,
) -> dict:
    """录音期间自动把切片实时落盘云端，防止长录音断网或页面意外关闭丢失。"""
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以上传录音分片")
    if seq < 0 or seq >= MAX_CHUNKS_PER_SESSION:
        raise bad_request("录音分片序号超出限制")
    if not payload or len(payload) > MAX_CHUNK_BYTES:
        raise bad_request("单个录音分片为空或超过 20 MB")

    cdir = _chunk_dir(row.id, session_id)
    cdir.mkdir(parents=True, exist_ok=True)
    part_path = cdir / f"{seq:05d}.chunk"
    part_path.write_bytes(payload)

    chunk_files = sorted(cdir.glob("*.chunk"))
    total_bytes = sum(f.stat().st_size for f in chunk_files)
    if total_bytes > MAX_AUDIO_BYTES:
        part_path.unlink(missing_ok=True)
        raise bad_request("累计录音超过 400 MB 上限")

    meta = dict(row.metadata_json or {})
    meta["recording_session"] = {
        "session_id": session_id,
        "chunks_count": len(chunk_files),
        "total_bytes": total_bytes,
        "content_type": content_type,
        "duration_seconds": max(0, int(duration_seconds or 0)),
        "updated_at": utcnow().isoformat(),
    }
    row.metadata_json = meta
    if duration_seconds and duration_seconds > (row.duration_seconds or 0):
        row.duration_seconds = int(duration_seconds)
    row.status = "recording"
    db.flush()
    return meta["recording_session"]


def _run_transcription_job(meeting_id: int, actor_id: int, *, auto_analyze: bool = True) -> None:
    """后台独立事务执行长录音流式转写，完成后自动更新文本并按需触发 AI 分析。"""
    with _ACTIVE_JOBS_LOCK:
        if meeting_id in _ACTIVE_JOBS:
            return
        _ACTIVE_JOBS.add(meeting_id)
    try:
        db = SessionLocal()
        try:
            row = db.get(MeetingRecord, meeting_id)
            if not row or row.status == "deleted" or not row.audio_file_id:
                return
            audio = db.get(SysFile, row.audio_file_id)
            if not audio:
                return
            local_path = file_path(audio)
            duration_hint = row.duration_seconds or 0
            meta = dict(row.metadata_json or {})
            meta["transcription"] = {
                "status": "transcribing",
                "progress": 5,
                "processed_seconds": 0,
                "total_seconds": duration_hint,
                "segments_count": 0,
                "started_at": utcnow().isoformat(),
                "message": "正在解码并流式转写会议音频…",
            }
            row.metadata_json = meta
            row.status = "transcribing"
            if row.review_status in ("draft", "rejected"):
                row.review_status = "processing"
            db.commit()
        finally:
            db.close()

        def _report(pct: int, proc_sec: float, total_sec: int, seg_cnt: int) -> None:
            sdb = SessionLocal()
            try:
                r = sdb.get(MeetingRecord, meeting_id)
                if not r or r.status == "deleted":
                    return
                m = dict(r.metadata_json or {})
                tr = dict(m.get("transcription") or {})
                tr.update({
                    "status": "transcribing",
                    "progress": pct,
                    "processed_seconds": round(proc_sec, 1),
                    "total_seconds": total_sec,
                    "segments_count": seg_cnt,
                    "message": f"正在转写音频（已完成 {_format_ts(proc_sec)}）…",
                })
                m["transcription"] = tr
                r.metadata_json = m
                if total_sec and not r.duration_seconds:
                    r.duration_seconds = total_sec
                sdb.commit()
            except Exception:
                sdb.rollback()
            finally:
                sdb.close()

        transcript_text, segments, final_duration, error = _transcribe_audio_file(
            local_path, total_seconds_hint=duration_hint, on_progress=_report
        )

        db2 = SessionLocal()
        try:
            row = db2.get(MeetingRecord, meeting_id)
            if not row or row.status == "deleted":
                return
            meta = dict(row.metadata_json or {})
            if final_duration:
                row.duration_seconds = final_duration
            if transcript_text:
                row.transcript = transcript_text[:500000]
                row.transcript_segments = segments
                row.status = "transcribed"
                meta["transcription"] = {
                    "status": "ready",
                    "progress": 100,
                    "processed_seconds": final_duration,
                    "total_seconds": final_duration,
                    "segments_count": len(segments),
                    "finished_at": utcnow().isoformat(),
                    "message": f"转写完成，共 {len(segments)} 段",
                }
                row.metadata_json = meta
                if not (isinstance(row.whiteboard, dict) and row.whiteboard.get("nodes")):
                    row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=False, actor_id=actor_id)
                row.revision += 1
                db2.commit()

                # 转写成功后若开启 auto_analyze 且配置了 LLM，自动执行 AI 整理与白板构建
                if auto_analyze:
                    from app.integration import llm
                    if llm.enabled():
                        user = db2.get(SysUser, actor_id)
                        if user:
                            principal = build_principal(user)
                            try:
                                analyze(db2, principal, meeting_id)
                                db2.commit()
                            except Exception as exc:
                                log.warning("auto analyze failed meeting_id=%s err=%s", meeting_id, exc)
                                db2.rollback()
                                r2 = db2.get(MeetingRecord, meeting_id)
                                if r2:
                                    m2 = dict(r2.metadata_json or {})
                                    m2["ai_analysis"] = {
                                        **(m2.get("ai_analysis") or {}),
                                        "auto_error": str(exc)[:300],
                                    }
                                    r2.metadata_json = m2
                                    if r2.review_status == "processing":
                                        r2.review_status = "pending_review"
                                    db2.commit()
                    else:
                        if row.review_status == "processing":
                            row.review_status = "pending_review"
                            db2.commit()
            else:
                row.status = "uploaded"
                if row.review_status == "processing":
                    row.review_status = "draft"
                meta["transcription"] = {
                    "status": "failed",
                    "progress": 0,
                    "total_seconds": final_duration,
                    "finished_at": utcnow().isoformat(),
                    "message": error or "转写失败，请重试",
                }
                row.metadata_json = meta
                row.revision += 1
                db2.commit()
        finally:
            db2.close()
    except Exception:
        log.exception("meeting transcription job crashed meeting_id=%s", meeting_id)
    finally:
        with _ACTIVE_JOBS_LOCK:
            _ACTIVE_JOBS.discard(meeting_id)


def schedule_transcription(meeting_id: int, actor_id: int, *, auto_analyze: bool = True, sync: bool = False) -> None:
    if sync or settings.environment == "test":
        _run_transcription_job(meeting_id, actor_id, auto_analyze=auto_analyze)
    else:
        _TRANSCRIBE_EXECUTOR.submit(_run_transcription_job, meeting_id, actor_id, auto_analyze=auto_analyze)


def attach_audio(
    db,
    p,
    meeting_id: int,
    payload: bytes,
    filename: str,
    content_type: str,
    *,
    duration_seconds: int = 0,
    auto_analyze: bool = True,
    sync_transcribe: bool = False,
) -> tuple[MeetingRecord, bool]:
    """保存云端录音文件，清理分片缓存，并返回是否需要触发后台异步转写。"""
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以上传录音")
    if not payload or len(payload) > MAX_AUDIO_BYTES:
        raise bad_request("录音文件为空或超过 400 MB")

    safe_name = Path(filename or "meeting-audio.webm").name[:180]
    audio = save_bytes(
        db,
        data=payload,
        filename=safe_name,
        category="meeting",
        key=f"meeting/{row.id}/{safe_name}",
        uploader_id=p.id,
        content_type=content_type or "application/octet-stream",
    )
    row.audio_file_id = audio.id
    probed = probe_audio_duration(file_path(audio))
    if probed or duration_seconds:
        row.duration_seconds = probed or max(0, int(duration_seconds or 0))
    row.status = "transcribing"
    if row.review_status in ("draft", "rejected"):
        row.review_status = "processing"
    meta = dict(row.metadata_json or {})
    meta.pop("recording_session", None)
    meta["transcription"] = {
        "status": "queued",
        "progress": 2,
        "processed_seconds": 0,
        "total_seconds": row.duration_seconds or 0,
        "segments_count": 0,
        "queued_at": utcnow().isoformat(),
        "auto_analyze": bool(auto_analyze),
        "message": "录音已保存云端，正在排队自动转写…",
    }
    row.metadata_json = meta
    row.revision += 1
    db.flush()
    log_op(db, p.id, "meeting.audio.upload", "meeting_record", row.id,
           after={"file_id": audio.id, "size": len(payload), "duration_seconds": row.duration_seconds})
    return row, True


def finalize_audio_chunks(
    db,
    p,
    meeting_id: int,
    *,
    session_id: str,
    filename: str = "meeting-recording.webm",
    content_type: str = "audio/webm",
    duration_seconds: int = 0,
    auto_analyze: bool = True,
    full_payload: bytes | None = None,
    bookmarks: list | None = None,
) -> tuple[MeetingRecord, bool]:
    """结束分片录音：合并云端分片（或采用完整封装音频）落库并清理分片临时目录。"""
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以结束录音")
    if bookmarks is not None and isinstance(bookmarks, list):
        meta = dict(row.metadata_json or {})
        meta["bookmarks"] = bookmarks[:200]
        row.metadata_json = meta

    cdir = _chunk_dir(row.id, session_id)
    payload = full_payload or b""
    if not payload:
        if not cdir.is_dir():
            raise bad_request("未找到该录音会话的云端分片")
        parts = sorted(cdir.glob("*.chunk"))
        if not parts:
            raise bad_request("云端暂存录音分片为空")
        merged = bytearray()
        for part in parts:
            merged.extend(part.read_bytes())
            if len(merged) > MAX_AUDIO_BYTES:
                raise bad_request("合并后的录音超过 400 MB 上限")
        payload = bytes(merged)

    row, should_run = attach_audio(
        db,
        p,
        meeting_id,
        payload,
        filename,
        content_type,
        duration_seconds=duration_seconds,
        auto_analyze=auto_analyze,
    )
    shutil.rmtree(cdir, ignore_errors=True)
    return row, should_run


def retranscribe(db, p, meeting_id: int, *, auto_analyze: bool = False) -> MeetingRecord:
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以重新转写")
    if not row.audio_file_id:
        raise bad_request("当前会议还没有云端录音文件")
    meta = dict(row.metadata_json or {})
    meta["transcription"] = {
        "status": "queued",
        "progress": 2,
        "processed_seconds": 0,
        "total_seconds": row.duration_seconds or 0,
        "segments_count": 0,
        "queued_at": utcnow().isoformat(),
        "auto_analyze": bool(auto_analyze),
        "message": "已重新提交云端转写任务…",
    }
    row.metadata_json = meta
    row.status = "transcribing"
    if row.review_status == "draft":
        row.review_status = "processing"
    row.revision += 1
    db.flush()
    return row


def _extract_json_object(raw: str | None) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _summarize_long_transcript(llm_mod, title: str, transcript: str) -> str:
    """超过单窗长度的会议转写先自动分段提炼阶段纪要，确保 2~4 小时会议不超限。"""
    if len(transcript) <= LONG_TRANSCRIPT_CHUNK_CHARS:
        return transcript
    chunks: list[str] = []
    step = LONG_TRANSCRIPT_CHUNK_CHARS
    for start in range(0, len(transcript), step):
        chunks.append(transcript[start:start + step])
    chunks = chunks[:12]  # 最多约 28 万字
    digests: list[str] = []
    sys_prompt = (
        "你是企业会议分段提炼助手。将这一段会议转写浓缩为保真要点，"
        "严格保留人名、时间、金额、核心分歧、决策草案、风险阻塞和行动项，并尽量保留原始时间戳 [MM:SS]。"
    )
    for idx, chunk in enumerate(chunks, 1):
        out = llm_mod.complete(
            sys_prompt,
            f"会议标题：{title}\n第 {idx}/{len(chunks)} 段转写：\n{chunk}",
            temperature=0.1,
            max_tokens=2200,
            timeout_seconds=75,
        )
        if out and out.strip():
            digests.append(f"【第{idx}阶段】\n{out.strip()}")
        else:
            digests.append(f"【第{idx}阶段摘录】\n{chunk[:2200]}")
    return "\n\n".join(digests)


def analyze(db, p, meeting_id: int) -> MeetingRecord:
    row = get(db, p, meeting_id, lock=True)
    if not can_edit(p, row):
        raise forbidden("只有会议创建人或管理员可以发起 AI 整理")
    if not (row.transcript or "").strip() and not (row.summary or "").strip():
        raise bad_request("请先上传录音完成转写或填写会议内容，再进行 AI 整理")

    from app.integration import llm
    if not llm.enabled():
        raise bad_request("当前工作台尚未配置可用的 AI 模型")

    source_text = _summarize_long_transcript(llm, row.title, (row.transcript or "").strip())
    segments_brief = [
        {"id": s["id"], "time": _format_ts(s["start"]), "text": s["text"][:160]}
        for s in wb_service.normalize_segments(row.transcript_segments)[:40]
    ]
    bookmarks = (row.metadata_json or {}).get("bookmarks") or []
    prompt = json.dumps({
        "title": row.title,
        "transcript": source_text[:LONG_TRANSCRIPT_CHUNK_CHARS + 6000],
        "existing_summary": (row.summary or "")[:12000],
        "segments_index": segments_brief,
        "bookmarks": bookmarks[:30],
    }, ensure_ascii=False)

    system = (
        "你是企业高层会议分析与方案架构专家。只基于提供的会议材料输出严格 JSON 对象，绝不编造不存在的负责人、日期或结论，未知项留空字符串。\n"
        "JSON 字段必须包含：\n"
        "1. executive_conclusion: 字符串（1-2句凝练核心结论，用于管理层一眼看懂会议成果）\n"
        "2. summary: 字符串（结构化中文摘要，分【会议背景与议题】【关键讨论与方案对比】【最终结论】三部分）\n"
        "3. input_highlights: 对象数组，3-5条关键会议输入/原话依据，每项含 title, quote, evidence_ref（引用 segments_index 中的 id，无则留空）\n"
        "4. insights: 对象数组，2-4条 AI 方案洞察或路径建议，每项含 title, detail, evidence_ref\n"
        "5. decisions: 对象数组，每项含 title, detail, owner, status（固定 proposed）, evidence_ref\n"
        "6. risks: 对象数组，每项含 title, severity（high|medium|low）, mitigation, evidence_ref\n"
        "7. action_items: 对象数组，每项含 title, detail, owner, due_date（YYYY-MM-DD 或空）, priority（high|medium|low）, archive_target（tasks|project|kb|operations 之一）, evidence_ref\n"
        "8. keywords: 字符串数组（3-8个核心标签）"
    )
    raw = llm.complete(system, prompt, temperature=0.15, max_tokens=6000, timeout_seconds=110, json_mode=True)
    parsed = _extract_json_object(raw)
    if not parsed:
        raise bad_request("AI 返回格式无法解析，请稍后重试")

    lookup = _user_name_map(db)
    summary_val = str(parsed.get("summary") or row.summary or "").strip()[:100000]
    conclusion_val = str(parsed.get("executive_conclusion") or "").strip()[:1000]
    decisions = wb_service.normalize_decisions(parsed.get("decisions"))
    risks = wb_service.normalize_risks(parsed.get("risks"))
    actions = wb_service.normalize_action_items(parsed.get("action_items"), lookup)
    keywords = [str(k).strip()[:40] for k in (parsed.get("keywords") or []) if str(k).strip()][:20]

    row.summary = summary_val
    row.decisions = decisions
    row.risks = risks
    row.action_items = actions
    row.keywords = keywords

    meta = dict(row.metadata_json or {})
    meta["ai_analysis"] = {
        "executive_conclusion": conclusion_val,
        "input_highlights": parsed.get("input_highlights") if isinstance(parsed.get("input_highlights"), list) else [],
        "insights": parsed.get("insights") if isinstance(parsed.get("insights"), list) else [],
        "decisions": [d["title"] for d in decisions],
        "risks": [r["title"] for r in risks],
        "keywords": keywords,
        "analyzed_at": utcnow().isoformat(),
        "model": settings.llm_model,
    }
    row.metadata_json = meta
    row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=False, actor_id=p.id)
    row.status = "ready"
    if row.review_status not in ("approved", "archived"):
        row.review_status = "pending_review"
    row.revision += 1
    db.flush()
    log_op(db, p.id, "meeting.analyze", "meeting_record", row.id,
           after={"decisions": len(decisions), "actions": len(actions), "risks": len(risks)})
    return row


def review(
    db,
    p,
    meeting_id: int,
    *,
    action: str,
    note: str = "",
    expected_revision: int | None = None,
) -> MeetingRecord:
    """人工审核工作流：提交审核 / 审核通过 / 驳回修改 / 重新打开编辑。"""
    row = get(db, p, meeting_id, lock=True)
    if expected_revision is not None and row.revision != expected_revision:
        raise bad_request("会议内容已更新，请刷新后再审核")

    action = (action or "").strip().lower()
    note = (note or "").strip()[:2000]
    current = row.review_status or "draft"

    if action == "submit":
        if not can_edit(p, row):
            raise forbidden("只有会议创建人或管理员可以提交审核")
        if current not in {"draft", "rejected", "processing"}:
            raise bad_request("当前状态无需重复提交审核")
        if not (row.summary or row.transcript or row.decisions or row.action_items):
            raise bad_request("会议内容为空，请先录音转写或填写摘要再提交审核")
        row.review_status = "pending_review"
    elif action == "approve":
        if not can_review(p, row):
            raise forbidden("无权审核此会议")
        if current not in {"draft", "pending_review", "rejected"}:
            raise bad_request("当前会议已审核通过或已归档")
        if not (row.summary or row.decisions or row.action_items or row.transcript):
            raise bad_request("会议尚无有效结论或转写，不能直接审核通过")
        row.review_status = "approved"
        row.reviewer_id = p.id
        row.reviewed_at = utcnow()
        row.review_note = note
        # 将未定稿决策标记为已确认
        row.decisions = [
            {**d, "status": "confirmed"} if d.get("status") in ("", "proposed", None) else d
            for d in wb_service.normalize_decisions(row.decisions)
        ]
        if isinstance(row.whiteboard, dict) and row.whiteboard.get("nodes"):
            row.whiteboard = wb_service.build_whiteboard_from_meeting(row, preserve_positions=True, actor_id=p.id)
    elif action == "reject":
        if not can_review(p, row):
            raise forbidden("无权驳回此会议")
        if current not in {"pending_review", "approved"}:
            raise bad_request("当前状态不能执行驳回操作")
        if not note:
            raise bad_request("驳回时必须填写驳回意见与修改要求")
        row.review_status = "rejected"
        row.reviewer_id = p.id
        row.reviewed_at = utcnow()
        row.review_note = note
    elif action == "reopen":
        if not can_edit(p, row):
            raise forbidden("只有会议创建人或管理员可以重新打开修改")
        row.review_status = "pending_review"
        row.review_note = note
    else:
        raise bad_request("不支持的审核动作")

    logs = list(row.review_logs or [])
    logs.append({
        "action": action,
        "from_status": current,
        "to_status": row.review_status,
        "actor_id": p.id,
        "actor_name": p.user.name,
        "note": note,
        "revision": row.revision + 1,
        "at": utcnow().isoformat(),
    })
    row.review_logs = logs[-100:]
    row.revision += 1
    db.flush()
    log_op(db, p.id, f"meeting.review.{action}", "meeting_record", row.id,
           before={"review_status": current}, after={"review_status": row.review_status, "note": note})
    return row
