"""Anarlog 本地会议同步服务：支持本机 CLI/MCP 直连一键同步 + 云端通用导入/推送同步。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select

from app.core.audit import log_op
from app.core.response import bad_request
from app.core.timeutil import utcnow
from app.models import MeetingRecord
from app.services import anarlog_local, meeting_service, meeting_whiteboard as wb_service


def _parse_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def _extract_list(data: Any) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("meetings", "items", "data", "results"):
            val = data.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                nested = _extract_list(val)
                if nested:
                    return nested
        if any(k in data for k in ("id", "meeting_id", "title", "transcript", "summary")):
            return [data]
    return []


def _extract_meeting_id(item: dict) -> str:
    for key in ("id", "meeting_id", "external_id", "uid"):
        val = str(item.get(key) or "").strip()
        if val:
            return val
    # 兜底用标题+时间生成稳定幂等键
    sig = f"{item.get('title', '')}|{item.get('started_at') or item.get('start_time') or item.get('created_at') or ''}"
    return "hash-" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]


def _extract_segments(raw_transcript: Any) -> tuple[str, list[dict]]:
    if isinstance(raw_transcript, str):
        return raw_transcript.strip(), []
    segs: list[dict] = []
    entries = []
    if isinstance(raw_transcript, list):
        entries = raw_transcript
    elif isinstance(raw_transcript, dict):
        for key in ("segments", "utterances", "entries", "items", "data", "lines"):
            val = raw_transcript.get(key)
            if isinstance(val, list):
                entries = val
                break
        if not entries and isinstance(raw_transcript.get("text"), str):
            return raw_transcript["text"].strip(), []

    for idx, entry in enumerate(entries):
        if isinstance(entry, str) and entry.strip():
            segs.append({"id": f"seg-{idx + 1}", "start": float(idx * 10), "end": float((idx + 1) * 10), "speaker": "", "text": entry.strip()})
        elif isinstance(entry, dict):
            text = str(entry.get("text") or entry.get("content") or entry.get("utterance") or "").strip()
            if not text:
                continue
            start = entry.get("start") or entry.get("start_time") or entry.get("start_seconds") or entry.get("offset_ms")
            end = entry.get("end") or entry.get("end_time") or entry.get("end_seconds")
            if entry.get("offset_ms") is not None and start == entry.get("offset_ms"):
                start = float(start) / 1000.0
            try:
                start_f = max(0.0, float(start or 0))
            except (TypeError, ValueError):
                start_f = 0.0
            try:
                end_f = max(start_f, float(end or start_f))
            except (TypeError, ValueError):
                end_f = start_f
            speaker = str(entry.get("speaker") or entry.get("speaker_name") or entry.get("channel") or "").strip()[:64]
            segs.append({
                "id": f"seg-{idx + 1}",
                "start": round(start_f, 1),
                "end": round(end_f, 1),
                "speaker": speaker,
                "text": text,
            })
    segs = wb_service.normalize_segments(segs)
    return meeting_service.format_segments_transcript(segs), segs


def _extract_summary(item: dict) -> str:
    raw = item.get("summary") or item.get("notes") or item.get("enhanced_notes") or item.get("markdown") or ""
    if isinstance(raw, dict):
        return str(raw.get("content") or raw.get("markdown") or raw.get("text") or "").strip()
    if isinstance(raw, list):
        return "\n".join(str(x.get("content") or x.get("text") or x) if isinstance(x, dict) else str(x) for x in raw).strip()
    return str(raw or "").strip()


def _extract_duration(item: dict) -> int:
    for key in ("duration_seconds", "duration_sec", "duration"):
        val = item.get(key)
        if val is not None:
            try:
                iv = int(round(float(val)))
                if iv > 0:
                    return iv
            except (TypeError, ValueError):
                pass
    ms = item.get("duration_ms")
    if ms is not None:
        try:
            return max(0, int(round(float(ms) / 1000.0)))
        except (TypeError, ValueError):
            pass
    return 0


def anarlog_status(db, p) -> dict:
    local = anarlog_local.status()
    synced_rows = db.scalars(
        select(MeetingRecord)
        .where(MeetingRecord.status != "deleted", MeetingRecord.external_key.like("anarlog:%"))
        .order_by(MeetingRecord.updated_at.desc())
        .limit(200)
    ).all()
    readable = [r for r in synced_rows if meeting_service.can_read(p, r)]
    return {
        "local_available": bool(local.get("available")),
        "host_access": bool(local.get("host_access")),
        "binary": local.get("binary") or "",
        "message": local.get("message") or "",
        "database": (local.get("data") or {}).get("database") if isinstance(local.get("data"), dict) else None,
        "synced_count": len(readable),
        "last_synced_at": readable[0].updated_at.isoformat() if readable and readable[0].updated_at else None,
    }


def list_local_meetings(db, p, *, query: str = "", limit: int = 30) -> dict:
    status_info = anarlog_local.status()
    if not status_info.get("available"):
        return {
            "available": False,
            "message": status_info.get("message") or "当前服务器未直连本机 Anarlog，请使用云端推送命令或 JSON 导入同步。",
            "items": [],
        }
    res = anarlog_local.list_meetings(query=query, limit=max(1, min(int(limit or 30), 100)), offset=0)
    if not res.get("ok"):
        return {"available": False, "message": res.get("message") or "读取本机 Anarlog 会议列表失败", "items": []}
    raw_items = _extract_list(res.get("data"))
    ext_keys = [f"anarlog:{_extract_meeting_id(it)}" for it in raw_items]
    existing_map = {}
    if ext_keys:
        for row in db.scalars(select(MeetingRecord).where(MeetingRecord.external_key.in_(ext_keys), MeetingRecord.status != "deleted")):
            existing_map[row.external_key] = row

    items = []
    for it in raw_items:
        aid = _extract_meeting_id(it)
        key = f"anarlog:{aid}"
        synced_row = existing_map.get(key)
        items.append({
            "anarlog_id": aid,
            "title": str(it.get("title") or it.get("name") or "未命名 Anarlog 会议").strip()[:200],
            "started_at": it.get("started_at") or it.get("start_time") or it.get("created_at"),
            "duration_seconds": _extract_duration(it),
            "folder": it.get("folder_path") or it.get("folder") or "",
            "summary_preview": _extract_summary(it)[:180],
            "synced": synced_row is not None,
            "meeting_id": synced_row.id if synced_row else None,
            "synced_at": synced_row.updated_at.isoformat() if synced_row and synced_row.updated_at else None,
        })
    return {"available": True, "message": f"已读取本机 Anarlog 会议 {len(items)} 场", "items": items}


def _fetch_full_local_transcript(anarlog_id: str) -> tuple[str, list[dict]]:
    all_entries: list[dict] = []
    offset = 0
    for _ in range(30):  # 最多拉取 6000 段
        res = anarlog_local.transcript(anarlog_id, offset=offset, limit=200)
        if not res.get("ok"):
            break
        data = res.get("data")
        batch = _extract_list(data)
        if not batch:
            # 某些版本直接返回纯文本
            if isinstance(data, dict) and isinstance(data.get("text"), str) and not all_entries:
                return data["text"].strip(), []
            break
        all_entries.extend(batch)
        next_offset = None
        if isinstance(data, dict):
            pg = data.get("pagination") if isinstance(data.get("pagination"), dict) else data
            next_offset = pg.get("next_offset")
        if next_offset is None or len(batch) < 200:
            break
        offset = int(next_offset)
    return _extract_segments(all_entries)


def _upsert_anarlog_meeting(
    db,
    p,
    payload: dict,
    *,
    visibility: str = "company",
    department_ids=None,
    member_ids=None,
    auto_analyze: bool = False,
    source_tag: str = "anarlog_local",
) -> tuple[MeetingRecord, str]:
    aid = _extract_meeting_id(payload)
    ext_key = f"anarlog:{aid}"[:128]
    title = str(payload.get("title") or payload.get("name") or f"Anarlog 会议 {aid[:8]}").strip()[:200]
    started_at = _parse_dt(payload.get("started_at") or payload.get("start_time") or payload.get("created_at")) or utcnow()
    duration = _extract_duration(payload)
    summary = _extract_summary(payload)
    transcript_raw = payload.get("transcript_segments") or payload.get("segments") or payload.get("transcript") or ""
    transcript_text, segments = _extract_segments(transcript_raw)
    if not transcript_text and isinstance(payload.get("transcript"), str):
        transcript_text = payload["transcript"].strip()
    actions = payload.get("action_items") or payload.get("tasks") or payload.get("todos") or []
    decisions = payload.get("decisions") or []
    risks = payload.get("risks") or []
    keywords = payload.get("keywords") or payload.get("tags") or []

    existing = db.scalar(
        select(MeetingRecord).where(MeetingRecord.external_key == ext_key, MeetingRecord.status != "deleted").with_for_update(of=MeetingRecord)
    )
    anarlog_meta = {
        "anarlog_id": aid,
        "folder": payload.get("folder_path") or payload.get("folder") or "",
        "participants": payload.get("participants") or payload.get("attendees") or [],
        "synced_at": utcnow().isoformat(),
        "synced_by": p.id,
        "synced_by_name": p.user.name,
    }

    if existing:
        if not meeting_service.can_edit(p, existing):
            # 不可覆盖他人已导入的会议，则保留可读返回
            return existing, "skipped"
        meta = dict(existing.metadata_json or {})
        meta["anarlog"] = anarlog_meta
        existing.title = title
        existing.started_at = started_at
        if duration:
            existing.duration_seconds = duration
        if transcript_text:
            existing.transcript = transcript_text[:500000]
        if segments:
            existing.transcript_segments = segments
        if summary and not existing.summary:
            existing.summary = summary[:100000]
        if actions and not existing.action_items:
            existing.action_items = wb_service.normalize_action_items(actions, meeting_service._user_name_map(db))
        if decisions and not existing.decisions:
            existing.decisions = wb_service.normalize_decisions(decisions)
        if risks and not existing.risks:
            existing.risks = wb_service.normalize_risks(risks)
        existing.metadata_json = meta
        existing.whiteboard = wb_service.build_whiteboard_from_meeting(existing, preserve_positions=True, actor_id=p.id)
        existing.revision += 1
        db.flush()
        action_taken = "updated"
        row = existing
    else:
        row = meeting_service.create(
            db,
            p,
            title=title,
            started_at=started_at,
            duration_seconds=duration,
            visibility=visibility,
            department_ids=department_ids,
            member_ids=member_ids,
            transcript=transcript_text,
            transcript_segments=segments,
            summary=summary,
            decisions=decisions,
            risks=risks,
            keywords=keywords,
            action_items=actions,
            source=source_tag,
            metadata={"anarlog": anarlog_meta, "transcription": {"status": "ready", "progress": 100, "message": "同步自 Anarlog"}},
            external_key=ext_key,
        )
        action_taken = "created"

    if auto_analyze and (row.transcript or row.summary):
        from app.integration import llm
        if llm.enabled():
            try:
                meeting_service.analyze(db, p, row.id)
            except Exception:
                pass
    return row, action_taken


def sync_local_meetings(
    db,
    p,
    *,
    meeting_ids: list[str] | None = None,
    visibility: str = "company",
    department_ids=None,
    member_ids=None,
    auto_analyze: bool = False,
) -> dict:
    """从本机 Anarlog 一键同步勾选（或全部最近）会议进入共享会议库。"""
    status_info = anarlog_local.status()
    if not status_info.get("available"):
        raise bad_request(status_info.get("message") or "当前服务器未连接本机 Anarlog，请改用云端 CLI 推送命令或导入文件同步")

    target_ids = [str(x).strip() for x in (meeting_ids or []) if str(x).strip()]
    if not target_ids:
        listed = anarlog_local.list_meetings(limit=30, offset=0)
        if not listed.get("ok"):
            raise bad_request(listed.get("message") or "读取本机 Anarlog 会议失败")
        target_ids = [_extract_meeting_id(it) for it in _extract_list(listed.get("data"))]
    if not target_ids:
        return {"created": 0, "updated": 0, "skipped": 0, "items": [], "message": "本机 Anarlog 暂无可同步的会议"}

    counts = {"created": 0, "updated": 0, "skipped": 0}
    synced_views = []
    for aid in target_ids[:50]:
        detail_res = anarlog_local.get_meeting(aid)
        if not detail_res.get("ok"):
            continue
        data = detail_res.get("data")
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            item = dict(data["data"])
        elif isinstance(data, dict):
            item = dict(data)
        else:
            continue
        item.setdefault("id", aid)
        t_text, t_segs = _fetch_full_local_transcript(aid)
        if t_segs:
            item["transcript_segments"] = t_segs
        if t_text:
            item["transcript"] = t_text
        row, mode = _upsert_anarlog_meeting(
            db,
            p,
            item,
            visibility=visibility,
            department_ids=department_ids,
            member_ids=member_ids,
            auto_analyze=auto_analyze,
            source_tag="anarlog_local",
        )
        counts[mode] += 1
        synced_views.append(meeting_service.view(db, row, p))

    log_op(db, p.id, "meeting.anarlog.sync_local", "meeting_record", "batch", after=counts)
    return {
        **counts,
        "items": synced_views,
        "message": f"Anarlog 本机同步完成：新增 {counts['created']} 场，更新 {counts['updated']} 场",
    }


def import_anarlog_payload(
    db,
    p,
    raw_items: Any,
    *,
    visibility: str = "company",
    department_ids=None,
    member_ids=None,
    auto_analyze: bool = False,
) -> dict:
    """通用云端同步入口：接收本机同步脚本推送或用户导入的 Anarlog 会议数据并幂等入库。"""
    items = _extract_list(raw_items)
    if not items:
        raise bad_request("未识别到有效的 Anarlog 会议记录，请检查数据格式")
    counts = {"created": 0, "updated": 0, "skipped": 0}
    synced_views = []
    for item in items[:100]:
        row, mode = _upsert_anarlog_meeting(
            db,
            p,
            item,
            visibility=visibility,
            department_ids=department_ids,
            member_ids=member_ids,
            auto_analyze=auto_analyze,
            source_tag="anarlog_sync",
        )
        counts[mode] += 1
        synced_views.append(meeting_service.view(db, row, p))

    log_op(db, p.id, "meeting.anarlog.import", "meeting_record", "batch", after=counts)
    return {
        **counts,
        "items": synced_views,
        "message": f"Anarlog 云端同步完成：新增 {counts['created']} 场，更新 {counts['updated']} 场",
    }


def parse_anarlog_upload(filename: str, payload: bytes) -> list[dict]:
    """解析上传的 Anarlog 导出文件（.json / .md / .txt）。"""
    if not payload or len(payload) > 20 * 1024 * 1024:
        raise bad_request("导入文件为空或超过 20 MB")
    text = payload.decode("utf-8", errors="replace").strip()
    if not text:
        raise bad_request("文件内容为空")
    lower = (filename or "").lower()
    if lower.endswith(".json") or text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
            items = _extract_list(parsed)
            if items:
                return items
        except ValueError:
            pass
    # Markdown / TXT 会议笔记解析
    lines = text.splitlines()
    title = ""
    for ln in lines[:10]:
        m = re.match(r"^#{1,3}\s+(.+)$", ln.strip())
        if m:
            title = m.group(1).strip()
            break
    if not title:
        title = re.sub(r"\.[^.]+$", "", filename or "Anarlog 导入会议").strip() or "Anarlog 导入会议"
    summary, transcript = "", text
    m_split = re.split(r"^##\s*(?:Transcript|转写|会议转写|原文)\s*$", text, maxsplit=1, flags=re.MULTILINE | re.IGNORECASE)
    if len(m_split) == 2:
        summary, transcript = m_split[0].strip(), m_split[1].strip()
    return [{
        "id": "file-" + hashlib.sha1(payload).hexdigest()[:16],
        "title": title[:200],
        "summary": summary[:100000],
        "transcript": transcript[:500000],
    }]
