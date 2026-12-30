"""可交互方案白板引擎：自动分层生成、数据规范化，以及与会议输入、决策、风险、行动项的双向联动。"""
from __future__ import annotations

import uuid
from typing import Any

from app.core.timeutil import utcnow

VALID_NODE_TYPES = ("input", "insight", "decision", "risk", "action", "archive")
VALID_PRIORITIES = ("high", "medium", "low")
VALID_ARCHIVE_TARGETS = ("tasks", "project", "kb", "operations")

COLUMN_X = {
    "input": 48,
    "insight": 368,
    "decision": 688,
    "risk": 688,
    "action": 1008,
    "archive": 1328,
}


def _short_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _text(value: Any, limit: int = 2000) -> str:
    return str(value or "").strip()[:limit]


def _int_or_none(value: Any) -> int | None:
    try:
        iv = int(value)
        return iv if iv > 0 else None
    except (TypeError, ValueError):
        return None


def _float_val(value: Any, default: float) -> float:
    try:
        v = float(value)
        if v != v:  # NaN
            return default
        return max(-4000.0, min(12000.0, round(v, 1)))
    except (TypeError, ValueError):
        return default


def normalize_decisions(items: list[Any] | None) -> list[dict]:
    out: list[dict] = []
    for idx, raw in enumerate(items or []):
        if isinstance(raw, str):
            title = raw.strip()
            if not title:
                continue
            out.append({
                "id": f"dec-{idx + 1}",
                "title": title[:300],
                "detail": "",
                "owner": "",
                "owner_id": None,
                "status": "proposed",
                "evidence_ref": "",
                "whiteboard_node_id": f"wb-dec-{idx + 1}",
            })
        elif isinstance(raw, dict):
            title = _text(raw.get("title") or raw.get("content") or raw.get("text"), 300)
            if not title:
                continue
            item_id = _text(raw.get("id"), 64) or f"dec-{idx + 1}"
            out.append({
                "id": item_id,
                "title": title,
                "detail": _text(raw.get("detail") or raw.get("rationale") or raw.get("description"), 2000),
                "owner": _text(raw.get("owner"), 64),
                "owner_id": _int_or_none(raw.get("owner_id")),
                "status": _text(raw.get("status"), 24) or "proposed",
                "evidence_ref": _text(raw.get("evidence_ref") or raw.get("transcript_ref"), 64),
                "whiteboard_node_id": _text(raw.get("whiteboard_node_id"), 64) or f"wb-{item_id}",
            })
        if len(out) >= 100:
            break
    return out


def normalize_risks(items: list[Any] | None) -> list[dict]:
    out: list[dict] = []
    for idx, raw in enumerate(items or []):
        if isinstance(raw, str):
            title = raw.strip()
            if not title:
                continue
            out.append({
                "id": f"risk-{idx + 1}",
                "title": title[:300],
                "severity": "medium",
                "mitigation": "",
                "evidence_ref": "",
                "whiteboard_node_id": f"wb-risk-{idx + 1}",
            })
        elif isinstance(raw, dict):
            title = _text(raw.get("title") or raw.get("content") or raw.get("text"), 300)
            if not title:
                continue
            item_id = _text(raw.get("id"), 64) or f"risk-{idx + 1}"
            severity = _text(raw.get("severity") or raw.get("level"), 16).lower()
            if severity not in VALID_PRIORITIES:
                severity = "medium"
            out.append({
                "id": item_id,
                "title": title,
                "severity": severity,
                "mitigation": _text(raw.get("mitigation") or raw.get("plan") or raw.get("detail"), 2000),
                "evidence_ref": _text(raw.get("evidence_ref") or raw.get("transcript_ref"), 64),
                "whiteboard_node_id": _text(raw.get("whiteboard_node_id"), 64) or f"wb-{item_id}",
            })
        if len(out) >= 100:
            break
    return out


def normalize_action_items(items: list[Any] | None, user_lookup: dict[str, int] | None = None) -> list[dict]:
    out: list[dict] = []
    user_lookup = user_lookup or {}
    for idx, raw in enumerate(items or []):
        if isinstance(raw, str):
            title = raw.strip()
            if not title:
                continue
            raw = {"title": title}
        if not isinstance(raw, dict):
            continue
        title = _text(raw.get("title") or raw.get("content") or raw.get("text"), 300)
        if not title:
            continue
        item_id = _text(raw.get("id"), 64) or f"act-{idx + 1}"
        owner = _text(raw.get("owner") or raw.get("owner_name"), 64)
        owner_id = _int_or_none(raw.get("owner_id"))
        if owner_id is None and owner and owner in user_lookup:
            owner_id = user_lookup[owner]
        priority = _text(raw.get("priority"), 16).lower()
        if priority not in VALID_PRIORITIES:
            priority = "medium"
        target = _text(raw.get("archive_target"), 24).lower()
        if target not in VALID_ARCHIVE_TARGETS:
            target = "tasks"
        out.append({
            "id": item_id,
            "title": title,
            "detail": _text(raw.get("detail") or raw.get("description"), 2000),
            "owner": owner,
            "owner_id": owner_id,
            "due_date": _text(raw.get("due_date"), 32),
            "priority": priority,
            "status": _text(raw.get("status"), 24) or "pending",
            "archive_target": target,
            "evidence_ref": _text(raw.get("evidence_ref") or raw.get("transcript_ref"), 64),
            "whiteboard_node_id": _text(raw.get("whiteboard_node_id"), 64) or f"wb-{item_id}",
            "archived_task_id": _int_or_none(raw.get("archived_task_id")),
            "archived_milestone_id": _int_or_none(raw.get("archived_milestone_id")),
        })
        if len(out) >= 200:
            break
    return out


def normalize_segments(items: list[Any] | None) -> list[dict]:
    out: list[dict] = []
    for idx, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        text = _text(raw.get("text") or raw.get("content"), 8000)
        if not text:
            continue
        seg_id = _text(raw.get("id"), 64) or f"seg-{idx + 1}"
        try:
            start = max(0.0, round(float(raw.get("start") or 0), 2))
        except (TypeError, ValueError):
            start = 0.0
        try:
            end = max(start, round(float(raw.get("end") or start), 2))
        except (TypeError, ValueError):
            end = start
        out.append({
            "id": seg_id,
            "start": start,
            "end": end,
            "speaker": _text(raw.get("speaker"), 64),
            "text": text,
        })
        if len(out) >= 2000:
            break
    return out


def normalize_whiteboard(wb: dict | None, actor_id: int | None = None) -> dict:
    if not isinstance(wb, dict):
        wb = {}
    nodes: list[dict] = []
    seen_ids: set[str] = set()
    for raw in wb.get("nodes") or []:
        if not isinstance(raw, dict):
            continue
        ntype = _text(raw.get("type"), 24).lower()
        if ntype not in VALID_NODE_TYPES:
            ntype = "insight"
        nid = _text(raw.get("id"), 64) or _short_id(f"wb-{ntype}")
        if nid in seen_ids:
            continue
        seen_ids.add(nid)
        priority = _text(raw.get("priority"), 16).lower()
        if priority not in VALID_PRIORITIES:
            priority = "medium"
        target = _text(raw.get("archive_target"), 24).lower()
        if target not in VALID_ARCHIVE_TARGETS:
            target = "tasks"
        nodes.append({
            "id": nid,
            "type": ntype,
            "title": _text(raw.get("title"), 300) or "未命名节点",
            "content": _text(raw.get("content"), 2000),
            "x": _float_val(raw.get("x"), COLUMN_X.get(ntype, 368)),
            "y": _float_val(raw.get("y"), 60.0),
            "width": max(210.0, min(420.0, _float_val(raw.get("width"), 264.0))),
            "status": _text(raw.get("status"), 24) or "active",
            "owner": _text(raw.get("owner"), 64),
            "owner_id": _int_or_none(raw.get("owner_id")),
            "due_date": _text(raw.get("due_date"), 32),
            "priority": priority,
            "archive_target": target,
            "transcript_ref": _text(raw.get("transcript_ref") or raw.get("evidence_ref"), 64),
            "linked_kind": _text(raw.get("linked_kind"), 24),
            "linked_id": _text(raw.get("linked_id"), 64),
            "route": _text(raw.get("route"), 200),
            "pinned": bool(raw.get("pinned", False)),
        })
        if len(nodes) >= 160:
            break

    edges: list[dict] = []
    seen_edges: set[tuple[str, str]] = set()
    for raw in wb.get("edges") or []:
        if not isinstance(raw, dict):
            continue
        src = _text(raw.get("source"), 64)
        tgt = _text(raw.get("target"), 64)
        if not src or not tgt or src == tgt or src not in seen_ids or tgt not in seen_ids:
            continue
        if (src, tgt) in seen_edges:
            continue
        seen_edges.add((src, tgt))
        edges.append({
            "id": _text(raw.get("id"), 64) or f"edge-{src}-{tgt}",
            "source": src,
            "target": tgt,
            "label": _text(raw.get("label"), 64),
            "kind": _text(raw.get("kind"), 24) or "flow",
        })
        if len(edges) >= 320:
            break

    viewport_raw = wb.get("viewport") if isinstance(wb.get("viewport"), dict) else {}
    viewport = {
        "x": _float_val(viewport_raw.get("x"), 0.0),
        "y": _float_val(viewport_raw.get("y"), 0.0),
        "zoom": max(0.35, min(2.0, _float_val(viewport_raw.get("zoom"), 0.92))),
    }
    return {
        "version": 2,
        "nodes": nodes,
        "edges": edges,
        "viewport": viewport,
        "updated_at": utcnow().isoformat(),
        "updated_by": actor_id or wb.get("updated_by"),
    }


def build_whiteboard_from_meeting(row, *, preserve_positions: bool = True, preserve_custom: bool = True,
                                  actor_id: int | None = None) -> dict:
    """根据会议输入、AI 洞察、核心决策、风险、行动项与归档去向自动构建可交互方案白板。"""
    existing = row.whiteboard if isinstance(row.whiteboard, dict) else {}
    existing_nodes = {n.get("id"): n for n in (existing.get("nodes") or []) if isinstance(n, dict) and n.get("id")}
    ai = (row.metadata_json or {}).get("ai_analysis") or {}
    bookmarks = (row.metadata_json or {}).get("bookmarks") or []
    segments = normalize_segments(row.transcript_segments)
    decisions = normalize_decisions(row.decisions or ai.get("decisions"))
    risks = normalize_risks(row.risks or ai.get("risks"))
    actions = normalize_action_items(row.action_items)
    archives = list(row.archive_records or [])

    nodes: list[dict] = []
    edges: list[dict] = []

    def _pos(nid: str, col_type: str, row_idx: int, start_y: float = 56.0, gap_y: float = 166.0) -> tuple[float, float]:
        if preserve_positions and nid in existing_nodes:
            old = existing_nodes[nid]
            return _float_val(old.get("x"), COLUMN_X[col_type]), _float_val(old.get("y"), start_y + row_idx * gap_y)
        return float(COLUMN_X[col_type]), round(start_y + row_idx * gap_y, 1)

    # 1. 输入列（会议源、打点记录、关键转写依据）
    input_ids: list[str] = []
    input_highlights = ai.get("input_highlights") if isinstance(ai.get("input_highlights"), list) else []
    input_entries: list[dict] = []
    for idx, item in enumerate(input_highlights[:4]):
        if isinstance(item, dict):
            input_entries.append({
                "id": f"wb-input-hl-{idx + 1}",
                "title": _text(item.get("title") or f"会议输入 #{idx + 1}", 160),
                "content": _text(item.get("quote") or item.get("content") or item.get("text"), 600),
                "ref": _text(item.get("evidence_ref") or item.get("transcript_ref"), 64),
            })
        elif isinstance(item, str) and item.strip():
            input_entries.append({
                "id": f"wb-input-hl-{idx + 1}",
                "title": f"关键输入 #{idx + 1}",
                "content": item.strip()[:600],
                "ref": "",
            })
    for idx, bm in enumerate(bookmarks[:3]):
        if isinstance(bm, dict) and _text(bm.get("note") or bm.get("label"), 200):
            input_entries.append({
                "id": f"wb-input-bm-{idx + 1}",
                "title": f"现场打点 · {bm.get('time_label') or ''}".strip(" ·"),
                "content": _text(bm.get("note") or bm.get("label"), 400),
                "ref": _text(bm.get("segment_id"), 64),
            })
    if not input_entries:
        if segments:
            for idx, seg in enumerate(segments[:3]):
                input_entries.append({
                    "id": f"wb-input-seg-{idx + 1}",
                    "title": f"转写原话 #{idx + 1}",
                    "content": seg["text"][:220],
                    "ref": seg["id"],
                })
        else:
            snippet = (row.transcript or row.summary or "尚未录入会议转写内容，可开始录音或补充素材。").strip()[:260]
            input_entries.append({
                "id": "wb-input-main",
                "title": f"会议输入 · {row.title[:40]}",
                "content": snippet,
                "ref": segments[0]["id"] if segments else "",
            })

    for idx, entry in enumerate(input_entries[:5]):
        x, y = _pos(entry["id"], "input", idx)
        nodes.append({
            "id": entry["id"],
            "type": "input",
            "title": entry["title"],
            "content": entry["content"],
            "x": x,
            "y": y,
            "width": 264.0,
            "status": "verified",
            "transcript_ref": entry["ref"],
            "linked_kind": "input",
            "linked_id": entry["ref"] or entry["id"],
        })
        input_ids.append(entry["id"])

    # 2. AI 洞察与核心结论列
    insight_ids: list[str] = []
    conclusion = _text(ai.get("executive_conclusion"), 400) or _text(row.summary, 280)
    if conclusion:
        nid = "wb-insight-conclusion"
        x, y = _pos(nid, "insight", 0)
        nodes.append({
            "id": nid,
            "type": "insight",
            "title": "AI 核心结论",
            "content": conclusion,
            "x": x,
            "y": y,
            "width": 272.0,
            "status": "active",
            "linked_kind": "summary",
            "linked_id": "executive_conclusion",
        })
        insight_ids.append(nid)

    insights = ai.get("insights") if isinstance(ai.get("insights"), list) else []
    for idx, ins in enumerate(insights[:4]):
        if isinstance(ins, dict):
            title = _text(ins.get("title") or f"方案洞察 #{idx + 1}", 160)
            content = _text(ins.get("detail") or ins.get("content") or ins.get("summary"), 600)
            ref = _text(ins.get("evidence_ref"), 64)
        elif isinstance(ins, str) and ins.strip():
            title = f"方案洞察 #{idx + 1}"
            content = ins.strip()[:600]
            ref = ""
        else:
            continue
        nid = f"wb-insight-{idx + 1}"
        x, y = _pos(nid, "insight", len(insight_ids))
        nodes.append({
            "id": nid,
            "type": "insight",
            "title": title,
            "content": content,
            "x": x,
            "y": y,
            "width": 272.0,
            "status": "active",
            "transcript_ref": ref,
            "linked_kind": "insight",
            "linked_id": f"insight-{idx + 1}",
        })
        insight_ids.append(nid)

    for src in input_ids:
        if insight_ids:
            edges.append({"id": f"edge-{src}-{insight_ids[0]}", "source": src, "target": insight_ids[0], "label": "输入支撑", "kind": "input"})

    # 3. 核心决策与风险列
    decision_ids: list[str] = []
    col2_idx = 0
    for dec in decisions:
        nid = dec.get("whiteboard_node_id") or f"wb-{dec['id']}"
        x, y = _pos(nid, "decision", col2_idx)
        col2_idx += 1
        nodes.append({
            "id": nid,
            "type": "decision",
            "title": dec["title"],
            "content": dec.get("detail", ""),
            "x": x,
            "y": y,
            "width": 268.0,
            "status": dec.get("status") or "proposed",
            "owner": dec.get("owner", ""),
            "owner_id": dec.get("owner_id"),
            "transcript_ref": dec.get("evidence_ref", ""),
            "linked_kind": "decision",
            "linked_id": dec["id"],
        })
        decision_ids.append(nid)
        src = insight_ids[0] if insight_ids else (input_ids[0] if input_ids else "")
        if src:
            edges.append({"id": f"edge-{src}-{nid}", "source": src, "target": nid, "label": "形成决策", "kind": "decision"})

    risk_ids: list[str] = []
    for risk in risks:
        nid = risk.get("whiteboard_node_id") or f"wb-{risk['id']}"
        x, y = _pos(nid, "risk", col2_idx)
        col2_idx += 1
        nodes.append({
            "id": nid,
            "type": "risk",
            "title": risk["title"],
            "content": risk.get("mitigation", ""),
            "x": x,
            "y": y,
            "width": 268.0,
            "status": "open",
            "priority": risk.get("severity") or "medium",
            "transcript_ref": risk.get("evidence_ref", ""),
            "linked_kind": "risk",
            "linked_id": risk["id"],
        })
        risk_ids.append(nid)
        src = insight_ids[-1] if insight_ids else (input_ids[0] if input_ids else "")
        if src:
            edges.append({"id": f"edge-{src}-{nid}", "source": src, "target": nid, "label": "识别风险", "kind": "risk"})

    # 4. 行动项列
    action_ids: list[str] = []
    for idx, act in enumerate(actions):
        nid = act.get("whiteboard_node_id") or f"wb-{act['id']}"
        x, y = _pos(nid, "action", idx)
        nodes.append({
            "id": nid,
            "type": "action",
            "title": act["title"],
            "content": act.get("detail", ""),
            "x": x,
            "y": y,
            "width": 268.0,
            "status": "archived" if (act.get("archived_task_id") or act.get("archived_milestone_id")) else (act.get("status") or "pending"),
            "owner": act.get("owner", ""),
            "owner_id": act.get("owner_id"),
            "due_date": act.get("due_date", ""),
            "priority": act.get("priority") or "medium",
            "archive_target": act.get("archive_target") or "tasks",
            "transcript_ref": act.get("evidence_ref", ""),
            "linked_kind": "action",
            "linked_id": act["id"],
        })
        action_ids.append(nid)
        if decision_ids:
            src = decision_ids[idx % len(decision_ids)]
            edges.append({"id": f"edge-{src}-{nid}", "source": src, "target": nid, "label": "落地执行", "kind": "action"})
        elif insight_ids:
            edges.append({"id": f"edge-{insight_ids[0]}-{nid}", "source": insight_ids[0], "target": nid, "label": "落地执行", "kind": "action"})

    # 5. 已归档去向列
    for idx, rec in enumerate(archives[:8]):
        if not isinstance(rec, dict):
            continue
        nid = f"wb-archive-{rec.get('module', 'mod')}-{rec.get('target_id', idx)}"
        x, y = _pos(nid, "archive", idx)
        nodes.append({
            "id": nid,
            "type": "archive",
            "title": f"{rec.get('module_label') or rec.get('module')} · {rec.get('title') or rec.get('target_label') or ''}",
            "content": f"归档对象：{rec.get('target_label') or ''}\n时间：{str(rec.get('archived_at') or '')[:19]}",
            "x": x,
            "y": y,
            "width": 256.0,
            "status": "done",
            "route": _text(rec.get("route"), 200),
            "linked_kind": "archive",
            "linked_id": str(rec.get("target_id") or idx),
        })
        source_act_id = rec.get("source_action_id")
        matched_src = next((n["id"] for n in nodes if n["type"] == "action" and n.get("linked_id") == source_act_id), None)
        if not matched_src:
            matched_src = action_ids[0] if action_ids else (decision_ids[0] if decision_ids else (insight_ids[0] if insight_ids else ""))
        if matched_src:
            edges.append({"id": f"edge-{matched_src}-{nid}", "source": matched_src, "target": nid, "label": "已归档", "kind": "archive"})

    # 保留用户手工创建的自定义节点与连线
    generated_ids = {n["id"] for n in nodes}
    if preserve_custom:
        for old in existing.get("nodes") or []:
            if not isinstance(old, dict):
                continue
            oid = old.get("id")
            if oid and oid not in generated_ids and old.get("pinned"):
                nodes.append(old)
                generated_ids.add(oid)
        existing_edge_pairs = {(e["source"], e["target"]) for e in edges}
        for old_e in existing.get("edges") or []:
            if not isinstance(old_e, dict):
                continue
            s, t = old_e.get("source"), old_e.get("target")
            if s in generated_ids and t in generated_ids and (s, t) not in existing_edge_pairs:
                edges.append(old_e)
                existing_edge_pairs.add((s, t))

    viewport = existing.get("viewport") if isinstance(existing.get("viewport"), dict) else {"x": 0.0, "y": 0.0, "zoom": 0.88}
    return normalize_whiteboard({"nodes": nodes, "edges": edges, "viewport": viewport}, actor_id=actor_id)


def sync_whiteboard_to_meeting(row, wb: dict, *, user_lookup: dict[str, int] | None = None,
                               actor_id: int | None = None) -> dict:
    """保存白板并将决策、风险、行动项节点的增删改双向回写到会议结构化字段。"""
    normalized = normalize_whiteboard(wb, actor_id=actor_id)
    old_decisions = {d["id"]: d for d in normalize_decisions(row.decisions)}
    old_risks = {r["id"]: r for r in normalize_risks(row.risks)}
    old_actions = {a["id"]: a for a in normalize_action_items(row.action_items, user_lookup)}

    new_decisions: list[dict] = []
    new_risks: list[dict] = []
    new_actions: list[dict] = []
    user_lookup = user_lookup or {}

    for node in normalized["nodes"]:
        ntype = node["type"]
        if ntype == "decision":
            lid = node.get("linked_id") or node["id"].removeprefix("wb-")
            prev = old_decisions.get(lid, {})
            node["linked_kind"] = "decision"
            node["linked_id"] = lid
            new_decisions.append({
                "id": lid,
                "title": node["title"],
                "detail": node.get("content", ""),
                "owner": node.get("owner") or prev.get("owner", ""),
                "owner_id": node.get("owner_id") or prev.get("owner_id"),
                "status": node.get("status") or prev.get("status") or "proposed",
                "evidence_ref": node.get("transcript_ref") or prev.get("evidence_ref", ""),
                "whiteboard_node_id": node["id"],
            })
        elif ntype == "risk":
            lid = node.get("linked_id") or node["id"].removeprefix("wb-")
            prev = old_risks.get(lid, {})
            node["linked_kind"] = "risk"
            node["linked_id"] = lid
            new_risks.append({
                "id": lid,
                "title": node["title"],
                "severity": node.get("priority") or prev.get("severity") or "medium",
                "mitigation": node.get("content", ""),
                "evidence_ref": node.get("transcript_ref") or prev.get("evidence_ref", ""),
                "whiteboard_node_id": node["id"],
            })
        elif ntype == "action":
            lid = node.get("linked_id") or node["id"].removeprefix("wb-")
            prev = old_actions.get(lid, {})
            node["linked_kind"] = "action"
            node["linked_id"] = lid
            owner = node.get("owner") or prev.get("owner", "")
            owner_id = node.get("owner_id") or prev.get("owner_id") or (user_lookup.get(owner) if owner else None)
            new_actions.append({
                "id": lid,
                "title": node["title"],
                "detail": node.get("content", ""),
                "owner": owner,
                "owner_id": owner_id,
                "due_date": node.get("due_date") or prev.get("due_date", ""),
                "priority": node.get("priority") or prev.get("priority") or "medium",
                "status": node.get("status") or prev.get("status") or "pending",
                "archive_target": node.get("archive_target") or prev.get("archive_target") or "tasks",
                "evidence_ref": node.get("transcript_ref") or prev.get("evidence_ref", ""),
                "whiteboard_node_id": node["id"],
                "archived_task_id": prev.get("archived_task_id"),
                "archived_milestone_id": prev.get("archived_milestone_id"),
            })

    row.decisions = new_decisions
    row.risks = new_risks
    row.action_items = new_actions
    row.whiteboard = normalized
    return normalized
