"""多步复合工作流计划清单（U18 · Plan Checklist）。

从任务执行记录（steps / pending_actions / business_actions / business_results / artifacts / state / next_action）
与显式计划步骤中实时提炼结构化计划清单，清晰呈现“已完成 → 待本人确认 → 待续办下一步”。
"""
from __future__ import annotations

from typing import Any

VALID_STEP_STATUSES = frozenset({"completed", "running", "awaiting_confirmation", "pending", "failed", "cancelled"})

# 供主架构师在集成阶段可选挂接到 xiaoju_tools.py 的显式计划更新工具定义
PLAN_TOOL_SPEC: dict[str, Any] = {
    "name": "update_task_plan",
    "description": "当任务包含多步复合流程或确认后续办步骤时，更新并展示结构化执行计划清单。仅记录真实步骤，不能跳过确认单。",
    "parameters": {
        "type": "object",
        "properties": {
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": 20,
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "maxLength": 48},
                        "title": {"type": "string", "minLength": 1, "maxLength": 120},
                        "status": {
                            "type": "string",
                            "enum": ["pending", "running", "awaiting_confirmation", "completed", "failed", "cancelled"],
                        },
                        "detail": {"type": "string", "maxLength": 300},
                        "action_id": {"type": "string", "maxLength": 64},
                        "receipt_id": {"type": "string", "maxLength": 64},
                    },
                    "required": ["title", "status"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["steps"],
        "additionalProperties": False,
    },
}


def _clean_text(value: Any, limit: int = 240) -> str:
    text = str(value or "").strip()
    return text[:limit]


def _normalize_status(raw: str | None, *, fallback: str = "pending") -> str:
    value = str(raw or "").strip().lower()
    mapping = {
        "succeeded": "completed",
        "success": "completed",
        "done": "completed",
        "executed": "completed",
        "completed": "completed",
        "running": "running",
        "in_progress": "running",
        "executing": "running",
        "awaiting_confirmation": "awaiting_confirmation",
        "waiting_confirmation": "awaiting_confirmation",
        "pending": "pending",
        "queued": "pending",
        "todo": "pending",
        "waiting_input": "pending",
        "waiting_admin": "pending",
        "failed": "failed",
        "error": "failed",
        "denied": "failed",
        "expired": "failed",
        "stale": "failed",
        "cancelled": "cancelled",
        "canceled": "cancelled",
    }
    return mapping.get(value, fallback)


def _action_status(action_state: str | None) -> str:
    st = str(action_state or "").strip().lower()
    if st == "pending":
        return "awaiting_confirmation"
    if st == "executed":
        return "completed"
    if st == "executing":
        return "running"
    if st == "cancelled":
        return "cancelled"
    if st in {"failed", "expired", "stale", "denied"}:
        return "failed"
    return "pending"


def _step_item(
    step_id: str,
    title: str,
    status: str,
    *,
    detail: str = "",
    action_id: str | None = None,
    receipt_id: str | None = None,
    duration_ms: int | None = None,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "title": _clean_text(title, 120) or "执行步骤",
        "status": status if status in VALID_STEP_STATUSES else "pending",
        "detail": _clean_text(detail, 300),
        "action_id": str(action_id) if action_id else None,
        "receipt_id": str(receipt_id) if receipt_id else None,
        "duration_ms": int(duration_ms) if isinstance(duration_ms, (int, float)) and duration_ms >= 0 else None,
    }


def parse_explicit_plan(raw_steps: Any) -> list[dict[str, Any]]:
    """解析并规范化显式传入的计划步骤列表（如来自模型 `update_task_plan` 工具或任务字段）。"""
    if not isinstance(raw_steps, list):
        return []
    parsed: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_steps[:20], start=1):
        if not isinstance(item, dict):
            continue
        title = _clean_text(item.get("title") or item.get("label"), 120)
        if not title:
            continue
        sid = _clean_text(item.get("id"), 48) or f"plan-{idx}"
        if sid in seen_ids:
            sid = f"{sid}-{idx}"
        seen_ids.add(sid)
        parsed.append(
            _step_item(
                sid,
                title,
                _normalize_status(item.get("status") or item.get("state")),
                detail=_clean_text(item.get("detail") or item.get("message"), 300),
                action_id=item.get("action_id"),
                receipt_id=item.get("receipt_id"),
                duration_ms=item.get("duration_ms"),
            )
        )
    return parsed


def apply_plan_update(existing_steps: list[dict[str, Any]] | None, updates: Any) -> list[dict[str, Any]]:
    """按步骤 `id` 增量合并显式计划更新；若 `updates` 是完整新列表则按顺序保留并覆盖同 ID 项。"""
    incoming = parse_explicit_plan(updates)
    if not existing_steps:
        return incoming
    by_id = {step["id"]: dict(step) for step in parse_explicit_plan(existing_steps)}
    ordered_ids = list(by_id.keys())
    for step in incoming:
        if step["id"] in by_id:
            merged = by_id[step["id"]]
            merged.update({k: v for k, v in step.items() if v is not None and v != ""})
            merged["status"] = step["status"]
        else:
            by_id[step["id"]] = step
            ordered_ids.append(step["id"])
    return [by_id[sid] for sid in ordered_ids]


def _collect_actions(task: dict[str, Any]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for key in ("business_actions", "pending_actions"):
        items = task.get(key)
        if not isinstance(items, list):
            continue
        for idx, action in enumerate(items):
            if not isinstance(action, dict):
                continue
            aid = str(action.get("id") or f"{key}-{idx}")
            if aid not in merged:
                order.append(aid)
                merged[aid] = dict(action)
            else:
                merged[aid].update(action)
    return [merged[aid] for aid in order]


def _action_detail(action: dict[str, Any], status: str) -> str:
    targets = action.get("targets") if isinstance(action.get("targets"), dict) else {}
    target_hint = " / ".join(f"{k}:{v}" for k, v in list(targets.items())[:2] if v)
    if status == "awaiting_confirmation":
        base = "待本人核对确认卡后执行"
        return f"{base}（{target_hint}）" if target_hint else base
    if status == "completed":
        return "本人已确认并执行完成，可查看回执"
    if status == "running":
        return "确认后正在执行业务操作"
    if status == "cancelled":
        return "本人已取消，未提交业务写入"
    return _clean_text(action.get("error") or "执行单已过期或未完成，需重新核对", 200)


def _format_summary(steps: list[dict[str, Any]], progress: dict[str, int], task_state: str) -> str:
    total = progress["total"]
    done = progress["done"]
    awaiting = progress["awaiting_confirmation"]
    running_titles = [s["title"] for s in steps if s["status"] == "running"]
    failed_count = sum(1 for s in steps if s["status"] == "failed")
    pending_count = sum(1 for s in steps if s["status"] == "pending")
    cancelled_count = sum(1 for s in steps if s["status"] == "cancelled")

    if total == 0:
        return "暂无执行计划步骤"

    if awaiting > 0:
        chain = [f"已完成 {done}/{total} 步", f"待本人确认 {awaiting} 项"]
        if pending_count > 0:
            chain.append(f"待续办下一步（{pending_count} 项）")
        return " → ".join(chain)

    if task_state == "running" or running_titles:
        current = running_titles[-1] if running_titles else "处理中"
        return f"执行中（已完成 {done}/{total} 步，当前：{current}）"

    if task_state == "failed" or failed_count > 0:
        if done > 0:
            return f"部分完成（已完成 {done}/{total} 步，未完成/失败 {failed_count} 步）"
        return f"任务未完成（共 {total} 步，失败 {max(failed_count, 1)} 步）"

    if task_state == "cancelled" or (cancelled_count == total and total > 0):
        return f"任务已取消（已完成 {done}/{total} 步）"

    if done == total:
        return f"全部 {total} 步已完成（100%）"

    if pending_count > 0:
        return f"已完成 {done}/{total} 步 → 待续办下一步（{pending_count} 项）"

    return f"已完成 {done}/{total} 步（{progress['pct']}%）"


def build_task_plan(task: dict[str, Any] | None) -> dict[str, Any]:
    """实时构建结构化多步工作流计划清单（Plan Checklist）。

    返回结构：
    ```python
    {
        "steps": [
            {
                "id": str,
                "title": str,
                "status": "completed" | "running" | "awaiting_confirmation" | "pending" | "failed" | "cancelled",
                "detail": str,
                "action_id": str | None,
                "receipt_id": str | None,
                "duration_ms": int | None,
            }
        ],
        "progress": {
            "done": int,
            "total": int,
            "awaiting_confirmation": int,
            "pct": int,
        },
        "summary": str,
    }
    ```
    """
    if not isinstance(task, dict):
        task = {}

    task_state = str(task.get("state") or "queued").strip().lower()
    actions = _collect_actions(task)
    actions_by_id = {str(a.get("id")): a for a in actions if a.get("id")}
    results = [r for r in (task.get("business_results") or []) if isinstance(r, dict)]
    results_by_id = {str(r.get("result_id")): r for r in results if r.get("result_id")}
    artifacts = [a for a in (task.get("artifacts") or []) if isinstance(a, dict)]

    # 1. 若任务包含显式计划（plan_steps / explicit_plan），优先以显式计划为骨架并与实时执行单/回执对齐
    explicit = parse_explicit_plan(task.get("plan_steps") or task.get("explicit_plan"))
    steps: list[dict[str, Any]] = []
    linked_action_ids: set[str] = set()
    linked_receipt_ids: set[str] = set()
    next_actions_added: set[str] = set()

    if explicit:
        for item in explicit:
            aid = item.get("action_id")
            rid = item.get("receipt_id")
            if aid and aid in actions_by_id:
                action = actions_by_id[aid]
                linked_action_ids.add(aid)
                st = _action_status(action.get("state"))
                item["status"] = st
                if action.get("result_id"):
                    item["receipt_id"] = str(action["result_id"])
                    linked_receipt_ids.add(str(action["result_id"]))
                if not item["detail"]:
                    item["detail"] = _action_detail(action, st)
            elif rid and rid in results_by_id:
                rec = results_by_id[rid]
                linked_receipt_ids.add(rid)
                item["status"] = "completed" if rec.get("ok", True) else "failed"
            steps.append(item)
    else:
        # 2. 从执行步骤 steps 提取
        raw_steps = [s for s in (task.get("steps") or []) if isinstance(s, dict)]
        for idx, raw in enumerate(raw_steps, start=1):
            tool = str(raw.get("tool") or "")
            raw_state = str(raw.get("state") or "pending").strip().lower()
            if raw_state == "succeeded":
                st = "completed"
            elif raw_state == "running":
                st = "failed" if task_state == "failed" else "cancelled" if task_state == "cancelled" else "running"
            elif raw_state == "pending":
                st = "failed" if task_state == "failed" else "pending"
            else:
                st = _normalize_status(raw_state)
            title = raw.get("label") or tool or f"执行步骤 {idx}"
            steps.append(
                _step_item(
                    f"step-{idx}",
                    title,
                    st,
                    detail=raw.get("message") or "",
                    action_id=raw.get("action_id"),
                    receipt_id=raw.get("receipt_id"),
                    duration_ms=raw.get("duration_ms"),
                )
            )
            if raw.get("action_id"):
                linked_action_ids.add(str(raw["action_id"]))
            if raw.get("receipt_id"):
                linked_receipt_ids.add(str(raw["receipt_id"]))

        # 3. 若直接业务查询（如直达核算）产生了独立业务回执，但 steps 中没有体现，则补充为已完成/失败步骤
        action_receipt_ids = {str(a.get("result_id")) for a in actions if a.get("result_id")}
        has_business_step = any("business" in str(s.get("tool") or "") for s in raw_steps)
        if results and not has_business_step:
            for idx, rec in enumerate(results, start=1):
                rid = str(rec.get("result_id") or f"res-{idx}")
                if rid in action_receipt_ids or rid in linked_receipt_ids:
                    continue
                linked_receipt_ids.add(rid)
                rec_ok = rec.get("ok", True) and rec.get("status") != "denied"
                steps.append(
                    _step_item(
                        f"receipt-{idx}",
                        rec.get("title") or rec.get("operation_id") or "业务查询核验",
                        "completed" if rec_ok else "failed",
                        detail=rec.get("message") or "",
                        receipt_id=rec.get("result_id"),
                    )
                )

    # 4. 合并未关联的业务执行单（待本人确认 / 已执行 / 已取消 / 失败）以及对应的 next_action 续办步骤
    for idx, action in enumerate(actions, start=1):
        aid = str(action.get("id") or f"action-{idx}")
        st = _action_status(action.get("state"))
        rid = str(action.get("result_id")) if action.get("result_id") else None
        if aid not in linked_action_ids:
            linked_action_ids.add(aid)
            if rid:
                linked_receipt_ids.add(rid)
            title = action.get("title") or action.get("operation_id") or "待确认业务操作"
            steps.append(
                _step_item(
                    f"action-{aid}",
                    title,
                    st,
                    detail=_action_detail(action, st),
                    action_id=action.get("id"),
                    receipt_id=rid,
                )
            )
        next_act = _clean_text(action.get("next_action"), 160)
        if next_act and next_act not in next_actions_added:
            next_actions_added.add(next_act)
            if st == "cancelled":
                next_status, next_detail = "cancelled", "前置操作已取消，后续步骤未执行"
            elif st == "awaiting_confirmation":
                next_status, next_detail = "pending", "等待本人确认上一步后继续办理"
            elif st == "completed":
                next_status, next_detail = "pending", "上一步已确认，待续办下一步"
            else:
                next_status, next_detail = "pending", "等待前置步骤完成后续办"
            steps.append(
                _step_item(
                    f"next-{aid}",
                    f"待续办：{next_act}",
                    next_status,
                    detail=next_detail,
                    action_id=action.get("id"),
                )
            )

    # 5. 检查顶层 task["next_action"]
    top_next = _clean_text(task.get("next_action"), 160)
    if top_next and top_next not in next_actions_added:
        next_actions_added.add(top_next)
        steps.append(
            _step_item(
                "next-task",
                f"待续办：{top_next}",
                "cancelled" if task_state == "cancelled" else "pending",
                detail="待前序确认或阶段完成后继续办理",
            )
        )

    # 6. 若存在图表/结构化报表产物，且 steps 中没有显式渲染步骤，补充交付步骤
    has_artifact_step = any(
        "artifact" in str(s.get("tool") or "")
        or "报表" in str(s.get("label") or s.get("title") or "")
        or "图表" in str(s.get("label") or s.get("title") or "")
        for s in (task.get("steps") or [])
        if isinstance(s, dict)
    ) or any("图表" in s["title"] or "报表" in s["title"] for s in steps)
    if artifacts and not has_artifact_step:
        titles = "、".join(_clean_text(a.get("title"), 30) for a in artifacts[:2] if a.get("title"))
        steps.append(
            _step_item(
                "artifacts-summary",
                f"生成可视化报表产出（{len(artifacts)} 项）",
                "completed",
                detail=titles,
            )
        )

    # 7. 若仍无任何步骤（例如排队中、思考中、纯对话完成或早期失败），生成语义清晰的兜底步骤
    if not steps:
        fallback_map = {
            "queued": ("准备执行任务", "pending"),
            "running": ("分析需求并规划执行", "running"),
            "stopping": ("正在停止任务", "running"),
            "awaiting_confirmation": ("等待本人核对确认单", "awaiting_confirmation"),
            "waiting_input": ("等待补充必要信息", "pending"),
            "waiting_admin": ("等待管理员完成配置或授权", "pending"),
            "succeeded": ("整理并输出答复", "completed"),
            "partial": ("部分完成，保留已有结果", "failed"),
            "failed": ("任务执行失败或中断", "failed"),
            "cancelled": ("任务已取消", "cancelled"),
        }
        title, st = fallback_map.get(task_state, ("执行任务", "pending"))
        steps.append(
            _step_item(
                "step-1",
                title,
                st,
                detail=_clean_text(task.get("message"), 200) if st in {"failed", "cancelled", "pending"} else "",
            )
        )

    total = len(steps)
    done = sum(1 for s in steps if s["status"] == "completed")
    awaiting = sum(1 for s in steps if s["status"] == "awaiting_confirmation")
    pct = round(done * 100 / total) if total > 0 else 0
    progress = {
        "done": done,
        "total": total,
        "awaiting_confirmation": awaiting,
        "pct": pct,
    }
    summary = _format_summary(steps, progress, task_state)
    return {
        "steps": steps,
        "progress": progress,
        "summary": summary,
    }
