"""小聚 AI 治理观测与遥测聚合服务（U22）。

负责：
1. 记录小聚任务遥测（模型、模式、角色画像、快路径命中、降级触发、耗时、Token 与估算费用、脱敏错误归因）。
2. 自动同步写入 SHA-256 防篡改审计哈希链存证（audit_chain）。
3. 追踪业务写入确认单采纳状态（accepted / edited / rejected / expired）。
4. 聚合管理员 AI 治理观测看板全维指标（含 MCP 调用概览与最新审计链校验摘要）。
"""
from __future__ import annotations

import json
import logging
import math
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.response import bad_request
from app.core.timeutil import TZ, now, utcnow
from app.models import LogMcpAudit, McpTool, SysUser
from app.models.ext_xiaoju_governance import XiaojuTelemetryEvent
from app.services import audit_chain

log = logging.getLogger("xiaoju.telemetry")

CONFIRM_OUTCOMES = frozenset({"accepted", "edited", "rejected", "expired"})
ERROR_CATEGORIES = frozenset({"timeout", "rate_limit", "permission", "validation", "model_error", "cancelled"})

# 7 款平台主流授权模型参考费率（单位：人民币元 / 100 万 Token，input_cny_per_m, output_cny_per_m）
MODEL_RATES_CNY_PER_MILLION: dict[str, tuple[float, float]] = {
    "deepseek-v4.1-flash-1214": (2.0, 8.0),
    "deepseek-v4.1-flash-1017": (2.0, 8.0),
    "qwen3.8-max": (12.0, 36.0),
    "kimi-k3.1-pro": (10.0, 30.0),
    "kimi-k3": (6.0, 24.0),
    "minimax-m4": (4.0, 16.0),
    "glm-5.3-flashx": (1.5, 6.0),
}
_PREFIX_RATES: tuple[tuple[str, tuple[float, float]], ...] = (
    ("deepseek", (2.0, 8.0)),
    ("qwen", (10.0, 30.0)),
    ("kimi", (8.0, 24.0)),
    ("minimax", (4.0, 16.0)),
    ("glm", (1.5, 6.0)),
    ("claude", (21.0, 105.0)),
    ("gpt", (18.0, 72.0)),
)
DEFAULT_MODEL_RATE: tuple[float, float] = (3.0, 12.0)


def model_rate(model: str | None) -> tuple[float, float]:
    key = (model or "").strip().lower()
    if key in MODEL_RATES_CNY_PER_MILLION:
        return MODEL_RATES_CNY_PER_MILLION[key]
    for prefix, rate in _PREFIX_RATES:
        if prefix in key:
            return rate
    return DEFAULT_MODEL_RATE


def estimate_cost_cny(
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
) -> float:
    in_tok = max(0, int(input_tokens or 0))
    out_tok = max(0, int(output_tokens or 0))
    cache_tok = max(0, int(cache_read_tokens or 0))
    in_rate, out_rate = model_rate(model)
    cost = (in_tok * in_rate + cache_tok * in_rate * 0.1 + out_tok * out_rate) / 1_000_000.0
    return round(cost, 6)


def classify_error(state: str, message: str = "", error: str = "") -> str | None:
    """脱敏错误归因分类：仅返回标准枚举值，不保留异常堆栈或敏感字段。"""
    st = (state or "").strip().lower()
    if st == "cancelled":
        return "cancelled"
    text_blob = f"{message or ''} {error or ''}".lower()
    if st not in {"failed", "partial"} and not error:
        return None
    if any(k in text_blob for k in ("超时", "timeout", "timed out", "deadline")):
        return "timeout"
    if any(k in text_blob for k in ("限流", "频繁", "429", "rate_limit", "rate limit", "quota", "too many")):
        return "rate_limit"
    if any(k in text_blob for k in ("权限", "无权", "禁止", "403", "forbidden", "denied", "未开通", "未授权", "不可见")):
        return "permission"
    if any(k in text_blob for k in ("参数", "格式", "必填", "校验", "无效", "缺失", "bad request", "400", "冲突", "不存在", "未找到")):
        return "validation"
    if any(k in text_blob for k in ("取消", "停止", "中断", "cancel", "abort")):
        return "cancelled"
    return "model_error"


_META_WRAPPER_TOOLS = frozenset({
    "list_business_capabilities",
    "describe_business_operation",
    "execute_business_operation",
    "read_business_result",
    "read_business_action",
})


def _extract_operations(task: dict[str, Any]) -> list[str]:
    ops: list[str] = []
    seen: set[str] = set()

    def push(name: Any) -> None:
        clean = str(name or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            ops.append(clean[:80])

    for receipt in task.get("business_results") or []:
        if isinstance(receipt, dict):
            push(receipt.get("operation_id") or receipt.get("tool"))
    for action in task.get("business_actions") or []:
        if isinstance(action, dict):
            push(action.get("operation_id"))
    for op in task.get("operations") or []:
        push(op)
    has_concrete = bool(ops)
    for step in task.get("steps") or []:
        if isinstance(step, dict):
            name = step.get("operation_id") or step.get("tool")
            if has_concrete and name in _META_WRAPPER_TOOLS:
                continue
            push(name)
    return ops[:50]


def _extract_tokens(task: dict[str, Any]) -> tuple[int, int]:
    metrics = task.get("metrics") or {}
    usage = metrics.get("usage") if isinstance(metrics.get("usage"), dict) else {}
    raw_in = (
        metrics.get("input_tokens")
        or metrics.get("prompt_tokens")
        or usage.get("input_tokens")
        or usage.get("prompt_tokens")
        or task.get("input_tokens")
        or 0
    )
    raw_out = (
        metrics.get("output_tokens")
        or metrics.get("completion_tokens")
        or usage.get("output_tokens")
        or usage.get("completion_tokens")
        or task.get("output_tokens")
        or 0
    )
    return max(0, int(raw_in)), max(0, int(raw_out))


def _infer_confirm_outcome(task: dict[str, Any]) -> str | None:
    actions = [a for a in (task.get("business_actions") or []) if isinstance(a, dict)]
    if not actions:
        return None
    latest = actions[-1]
    st = str(latest.get("state") or "").lower()
    if st == "executed":
        return "edited" if latest.get("version") else "accepted"
    if st == "cancelled":
        return "rejected"
    if st in {"expired", "stale"}:
        return "expired"
    return None


def record_task_telemetry(
    db: Session,
    task: dict[str, Any],
    *,
    user_id: int,
    dept_name: str = "",
    fastpath: bool = False,
    fallback_used: bool = False,
    persona_id: str | None = None,
    confirm_outcome: str | None = None,
    commit: bool = False,
) -> XiaojuTelemetryEvent | None:
    """持久化一条小聚任务遥测，并同步写入一条 SHA-256 防篡改审计存证。"""
    if confirm_outcome is not None and confirm_outcome not in CONFIRM_OUTCOMES:
        raise bad_request(f"无效的确认结果：{confirm_outcome}")

    metrics = task.get("metrics") or {}
    task_id = str(task.get("id") or task.get("task_id") or "")[:64]
    if not task_id:
        raise bad_request("缺少 task_id")

    session_id = task.get("session_id")
    model = (task.get("model") or None)
    mode = str(task.get("source_mode") or task.get("mode") or "business")[:24]
    state = str(task.get("state") or "unknown")[:32]

    raw_latency = metrics.get("latency_ms")
    if raw_latency is None and task.get("created_at") and task.get("updated_at"):
        try:
            raw_latency = int(max(0.0, (float(task["updated_at"]) - float(task["created_at"])) * 1000))
        except (TypeError, ValueError):
            raw_latency = 0
    latency_ms = max(0, int(raw_latency or 0))

    operations = _extract_operations(task)
    tool_calls_count = max(0, int(metrics.get("tool_calls_count") or metrics.get("tool_count") or len(operations)))
    turns = max(0, int(metrics.get("turns") or task.get("turns") or (1 if fastpath else max(1, len(task.get("steps") or [])))))
    input_tokens, output_tokens = _extract_tokens(task)
    cache_read_tokens = max(0, int(metrics.get("cache_read_tokens") or 0))
    est_cost = (
        0.0 if (fastpath and input_tokens == 0 and output_tokens == 0 and cache_read_tokens == 0)
        else estimate_cost_cny(model, input_tokens, output_tokens, cache_read_tokens)
    )

    resolved_dept = (dept_name or "").strip()
    if not resolved_dept:
        user = db.get(SysUser, user_id)
        if user and user.department:
            resolved_dept = user.department.name

    final_confirm = confirm_outcome if confirm_outcome is not None else _infer_confirm_outcome(task)
    err_cat = classify_error(state, str(task.get("message") or ""), str(task.get("error") or ""))
    ts = utcnow()

    event = XiaojuTelemetryEvent(
        task_id=task_id,
        session_id=str(session_id)[:64] if session_id else None,
        user_id=int(user_id),
        dept_name=resolved_dept[:64] if resolved_dept else None,
        model=str(model)[:80] if model else None,
        mode=mode,
        persona_id=str(persona_id)[:48] if persona_id else None,
        state=state,
        fastpath=bool(fastpath),
        fallback_used=bool(fallback_used),
        latency_ms=latency_ms,
        turns=turns,
        tool_calls_count=tool_calls_count,
        operations_json=json.dumps(operations, ensure_ascii=False),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        est_cost_cny=est_cost,
        confirm_outcome=final_confirm,
        error_category=err_cat,
        created_at=ts,
    )
    db.add(event)
    db.flush()

    audit_chain.append_audit_hash(
        db,
        user_id=int(user_id),
        action=f"xiaoju.task.{state}",
        target_type="xiaoju_task",
        target_id=task_id,
        payload={
            "telemetry_id": event.id,
            "session_id": event.session_id,
            "model": event.model,
            "mode": event.mode,
            "state": event.state,
            "fastpath": event.fastpath,
            "fallback_used": event.fallback_used,
            "latency_ms": event.latency_ms,
            "tool_calls_count": event.tool_calls_count,
            "operations": operations,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
            "est_cost_cny": est_cost,
            "confirm_outcome": final_confirm,
            "error_category": err_cat,
        },
        created_at=ts,
    )
    if commit:
        db.commit()
    return event


def record_confirm_outcome(
    db: Session,
    task_id: str,
    outcome: str,
    *,
    user_id: int | None = None,
    commit: bool = False,
) -> XiaojuTelemetryEvent | None:
    """更新指定任务的确认单最终采纳状态（accepted / edited / rejected / expired）并追加哈希存证。"""
    clean_outcome = (outcome or "").strip().lower()
    if clean_outcome not in CONFIRM_OUTCOMES:
        raise bad_request(f"确认结果必须为 {', '.join(sorted(CONFIRM_OUTCOMES))} 之一")

    event = db.scalar(
        select(XiaojuTelemetryEvent)
        .where(XiaojuTelemetryEvent.task_id == task_id)
        .order_by(XiaojuTelemetryEvent.id.desc())
        .limit(1)
    )
    if event is None:
        return None

    previous = event.confirm_outcome
    event.confirm_outcome = clean_outcome
    db.flush()

    audit_chain.append_audit_hash(
        db,
        user_id=user_id if user_id is not None else event.user_id,
        action=f"xiaoju.confirm.{clean_outcome}",
        target_type="xiaoju_task",
        target_id=task_id,
        payload={"telemetry_id": event.id, "previous_outcome": previous, "confirm_outcome": clean_outcome},
    )
    if commit:
        db.commit()
    return event


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * pct) - 1))
    return int(ordered[idx])


def _model_display_name(model_id: str) -> str:
    try:
        from app.services.xiaoju_sessions import model_meta
        return model_meta(model_id).get("name", model_id)
    except Exception:  # noqa: BLE001
        return model_id


def _build_mcp_overview(db: Session, since) -> dict[str, Any]:
    rows = db.execute(
        select(LogMcpAudit.outcome, func.count()).where(LogMcpAudit.called_at >= since).group_by(LogMcpAudit.outcome)
    ).all()
    by_outcome = {k: int(v) for k, v in rows}
    total_calls = sum(by_outcome.values())
    ok_calls = by_outcome.get("ok", 0)
    top_rows = db.execute(
        select(LogMcpAudit.tool_code, func.count(), func.avg(LogMcpAudit.cost_ms))
        .where(LogMcpAudit.called_at >= since)
        .group_by(LogMcpAudit.tool_code)
        .order_by(func.count().desc())
        .limit(10)
    ).all()
    tools = list(db.scalars(select(McpTool)).all())
    return {
        "total_calls": total_calls,
        "ok_calls": ok_calls,
        "denied_calls": by_outcome.get("denied", 0),
        "error_calls": by_outcome.get("error", 0),
        "rate_limited_calls": by_outcome.get("rate_limited", 0),
        "unauthorized_calls": by_outcome.get("unauthorized", 0),
        "success_rate": round(ok_calls / total_calls, 4) if total_calls else 0.0,
        "tools_total": len(tools),
        "tools_enabled": sum(1 for t in tools if t.enabled),
        "top_tools": [
            {"tool_code": code, "calls": int(cnt), "avg_ms": round(float(avg_ms or 0))}
            for code, cnt, avg_ms in top_rows
        ],
    }


def build_governance_overview(db: Session, days: int = 30) -> dict[str, Any]:
    """聚合管理员小聚 AI 治理观测看板全维指标。"""
    days = max(1, min(int(days), 365))
    since = utcnow() - timedelta(days=days)

    events = list(
        db.scalars(
            select(XiaojuTelemetryEvent)
            .where(XiaojuTelemetryEvent.created_at >= since)
            .order_by(XiaojuTelemetryEvent.created_at.asc(), XiaojuTelemetryEvent.id.asc())
        ).all()
    )

    total_tasks = len(events)
    state_counts = Counter(e.state for e in events)
    succeeded_tasks = state_counts.get("succeeded", 0)
    awaiting_tasks = state_counts.get("awaiting_confirmation", 0)
    failed_tasks = state_counts.get("failed", 0)
    cancelled_tasks = state_counts.get("cancelled", 0)
    # 成功率按成功完成（含正常生成待确认单）与纯 succeeded 双指标呈现，success_rate 默认采用 succeeded / total
    success_rate = round(succeeded_tasks / total_tasks, 4) if total_tasks else 0.0

    latencies = [int(e.latency_ms or 0) for e in events]
    avg_latency_ms = round(sum(latencies) / total_tasks) if total_tasks else 0
    p95_latency_ms = _percentile(latencies, 0.95)

    fastpath_count = sum(1 for e in events if e.fastpath)
    fallback_count = sum(1 for e in events if e.fallback_used)
    fastpath_hit_rate = round(fastpath_count / total_tasks, 4) if total_tasks else 0.0
    fallback_rate = round(fallback_count / total_tasks, 4) if total_tasks else 0.0

    confirm_counts = Counter(e.confirm_outcome for e in events if e.confirm_outcome)
    confirm_total = sum(confirm_counts.values())
    confirm_accepted = confirm_counts.get("accepted", 0)
    confirm_edited = confirm_counts.get("edited", 0)
    confirm_rejected = confirm_counts.get("rejected", 0)
    confirm_expired = confirm_counts.get("expired", 0)
    confirm_stats = {
        "total": confirm_total,
        "accepted": confirm_accepted,
        "edited": confirm_edited,
        "rejected": confirm_rejected,
        "expired": confirm_expired,
        "accept_rate": round(confirm_accepted / confirm_total, 4) if confirm_total else 0.0,
        "edit_rate": round(confirm_edited / confirm_total, 4) if confirm_total else 0.0,
        "reject_rate": round(confirm_rejected / confirm_total, 4) if confirm_total else 0.0,
        "adoption_rate": round((confirm_accepted + confirm_edited) / confirm_total, 4) if confirm_total else 0.0,
    }

    total_input_tokens = sum(int(e.input_tokens or 0) for e in events)
    total_output_tokens = sum(int(e.output_tokens or 0) for e in events)
    total_cost_cny = round(sum(float(e.est_cost_cny or 0.0) for e in events), 4)
    active_users = len({e.user_id for e in events})

    # 按模型维度聚合
    model_buckets: dict[str, list[XiaojuTelemetryEvent]] = defaultdict(list)
    for e in events:
        model_buckets[e.model or "fastpath/rule"].append(e)
    by_model = []
    for model_id, items in sorted(model_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        cnt = len(items)
        ok_cnt = sum(1 for x in items if x.state == "succeeded")
        eff_ok_cnt = sum(1 for x in items if x.state in {"succeeded", "awaiting_confirmation"})
        m_in = sum(int(x.input_tokens or 0) for x in items)
        m_out = sum(int(x.output_tokens or 0) for x in items)
        m_cost = round(sum(float(x.est_cost_cny or 0.0) for x in items), 4)
        by_model.append({
            "model": model_id,
            "model_name": "确定性快路径" if model_id == "fastpath/rule" else _model_display_name(model_id),
            "tasks": cnt,
            "calls": cnt,
            "succeeded": ok_cnt,
            "success_rate": round(ok_cnt / cnt, 4) if cnt else 0.0,
            "effective_success_rate": round(eff_ok_cnt / cnt, 4) if cnt else 0.0,
            "avg_latency_ms": round(sum(int(x.latency_ms or 0) for x in items) / cnt) if cnt else 0,
            "p95_latency_ms": _percentile([int(x.latency_ms or 0) for x in items], 0.95),
            "input_tokens": m_in,
            "output_tokens": m_out,
            "total_tokens": m_in + m_out,
            "est_cost_cny": m_cost,
            "cost_cny": m_cost,
        })

    # 高频业务能力 TOP20（已记录具体业务能力时自动剔除底层元工具，聚焦真实业务能力）
    op_counter: Counter[str] = Counter()
    op_ok_counter: Counter[str] = Counter()
    for e in events:
        try:
            ops = json.loads(e.operations_json or "[]")
            if isinstance(ops, list):
                cleaned_ops = [op.strip() for op in ops if isinstance(op, str) and op.strip()]
                concrete_ops = [op for op in cleaned_ops if op not in _META_WRAPPER_TOOLS]
                chosen = concrete_ops if concrete_ops else cleaned_ops
                is_ok = e.state in {"succeeded", "awaiting_confirmation"}
                for op in chosen:
                    op_counter[op] += 1
                    if is_ok:
                        op_ok_counter[op] += 1
        except ValueError:
            continue
    top_operations = [
        {
            "operation": op,
            "operation_id": op,
            "count": cnt,
            "calls": cnt,
            "success_rate": round(op_ok_counter[op] / cnt, 4) if cnt else 0.0,
        }
        for op, cnt in op_counter.most_common(20)
    ]

    # 每日趋势（Asia/Shanghai 时区，连续日期补零）
    day_buckets: dict[str, list[XiaojuTelemetryEvent]] = defaultdict(list)
    for e in events:
        dt_local = e.created_at.astimezone(TZ) if e.created_at.tzinfo else e.created_at.replace(tzinfo=TZ)
        day_buckets[dt_local.date().isoformat()].append(e)
    current_local = now().astimezone(TZ)
    day_keys = [(current_local - timedelta(days=i)).date().isoformat() for i in range(days - 1, -1, -1)]
    daily_trend = []
    for d in day_keys:
        items = day_buckets.get(d, [])
        cnt = len(items)
        succ_n = sum(1 for x in items if x.state == "succeeded")
        eff_succ_n = sum(1 for x in items if x.state in {"succeeded", "awaiting_confirmation"})
        daily_trend.append({
            "date": d,
            "tasks": cnt,
            "succeeded": succ_n,
            "failed": sum(1 for x in items if x.state == "failed"),
            "success_rate": round(eff_succ_n / cnt, 4) if cnt else 0.0,
            "avg_latency_ms": round(sum(int(x.latency_ms or 0) for x in items) / cnt) if cnt else 0,
            "total_tokens": sum(int(x.input_tokens or 0) + int(x.output_tokens or 0) for x in items),
            "est_cost_cny": round(sum(float(x.est_cost_cny or 0.0) for x in items), 4),
            "active_users": len({x.user_id for x in items}),
        })

    # 报错归因分布
    err_counter = Counter(e.error_category for e in events if e.error_category)
    err_total = sum(err_counter.values())
    error_breakdown = [
        {"category": cat, "count": cnt, "ratio": round(cnt / err_total, 4) if err_total else 0.0}
        for cat, cnt in err_counter.most_common()
    ]

    # 部门活跃排行
    dept_buckets: dict[str, list[XiaojuTelemetryEvent]] = defaultdict(list)
    for e in events:
        dept_buckets[e.dept_name or "未分配部门"].append(e)
    by_department = []
    for d_name, items in sorted(dept_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        by_department.append({
            "dept_name": d_name,
            "tasks": len(items),
            "active_users": len({x.user_id for x in items}),
            "total_tokens": sum(int(x.input_tokens or 0) + int(x.output_tokens or 0) for x in items),
            "est_cost_cny": round(sum(float(x.est_cost_cny or 0.0) for x in items), 4),
        })

    mcp_overview = _build_mcp_overview(db, since)
    chain_summary = audit_chain.verify_audit_chain(db, limit=1000)

    total_tokens_sum = total_input_tokens + total_output_tokens
    effective_success_rate = round((succeeded_tasks + awaiting_tasks) / total_tasks, 4) if total_tasks else 0.0
    summary_view = {
        "total_tasks": total_tasks,
        "succeeded_tasks": succeeded_tasks,
        "awaiting_confirmation_tasks": awaiting_tasks,
        "failed_tasks": failed_tasks,
        "success_rate": success_rate,
        "effective_success_rate": effective_success_rate,
        "avg_latency_ms": avg_latency_ms,
        "p95_latency_ms": p95_latency_ms,
        "fastpath_rate": fastpath_hit_rate,
        "fast_path_rate": fastpath_hit_rate,
        "fastpath_hit_rate": fastpath_hit_rate,
        "fallback_rate": fallback_rate,
        "confirm_accept_rate": confirm_stats.get("accept_rate", 0.0),
        "confirm_edit_rate": confirm_stats.get("edit_rate", 0.0),
        "confirm_reject_rate": confirm_stats.get("reject_rate", 0.0),
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_tokens": total_tokens_sum,
        "est_cost_cny": total_cost_cny,
        "estimated_cost_cny": total_cost_cny,
        "cost_cny": total_cost_cny,
        "active_users": active_users,
    }

    return {
        "days": days,
        "generated_at": current_local.isoformat(),
        "summary": summary_view,
        "total_tasks": total_tasks,
        "succeeded_tasks": succeeded_tasks,
        "awaiting_confirmation_tasks": awaiting_tasks,
        "failed_tasks": failed_tasks,
        "cancelled_tasks": cancelled_tasks,
        "success_rate": success_rate,
        "by_state": dict(state_counts),
        "avg_latency_ms": avg_latency_ms,
        "p95_latency_ms": p95_latency_ms,
        "fastpath_count": fastpath_count,
        "fastpath_hit_rate": fastpath_hit_rate,
        "fastpath_rate": fastpath_hit_rate,
        "fallback_count": fallback_count,
        "fallback_rate": fallback_rate,
        "confirm_stats": confirm_stats,
        "token_usage": {
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "total_tokens": total_tokens_sum,
            "est_cost_cny": total_cost_cny,
        },
        "active_users": active_users,
        "by_model": by_model,
        "models": by_model,
        "top_operations": top_operations,
        "top_capabilities": top_operations,
        "daily_trend": daily_trend,
        "error_breakdown": error_breakdown,
        "error_reasons": error_breakdown,
        "by_department": by_department,
        "departments": by_department,
        "mcp_overview": mcp_overview,
        "mcp_stats": mcp_overview,
        "audit_chain": chain_summary,
    }
