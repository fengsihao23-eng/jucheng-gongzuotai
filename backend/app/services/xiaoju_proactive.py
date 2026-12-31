"""小聚主动型定时数字员工（U17 · 纯只读聚合与智能推送）。

核心安全红线：
1. 100% 只读业务聚合：绝不执行任何业务写入、入账、改期、审核或催办。
2. 严格按用户隔离权限：为每位订阅用户独立构建专属 Principal，仅聚合该账号有权访问的模块，绝不跨权泄密。
3. 渠道降级隔离：企微推送仅在 `channel_wecom=True` 且企微 `live` 模式启用时尝试，单用户或单渠道异常记日志降级，绝不中断其他用户。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.deps import Principal, build_principal
from app.core.response import BizError, bad_request
from app.core.timeutil import TZ, month_of, month_range, now as current_now, utcnow, week_no, week_range
from app.models import BizContract, BizPayment, BizProject, SyncWecomApproval, SysNotify, SysUser
from app.models.ext_xiaoju_personas_proactive import XiaojuProactiveSubscription
from app.services import notify_service, xiaoju_access

log = logging.getLogger("xiaoju.proactive")

ZERO = Decimal("0")
MSG_DAILY_BRIEF = "xiaoju_daily_brief"
MSG_WEEKLY_RISK = "xiaoju_weekly_risk"
REF_PROACTIVE = "xiaoju_proactive"


def _money(amount: Any) -> str:
    if amount is None:
        return "待核实"
    val = Decimal(str(amount))
    return f"¥{val:,.2f}"


def _prompt_link(prompt: str, *, max_len: int = 240) -> str:
    """生成安全的工作台深链，确保编码后长度永远不超过 sys_notify.link(255) 上限且不截断转义符。"""
    prefix = "/xiaoju?prompt="
    text = prompt.strip()
    while text:
        url = prefix + quote(text, safe="")
        if len(url) <= max_len:
            return url
        text = text[:-1]
    return "/xiaoju"


def _as_tz(dt: datetime | None) -> datetime:
    base = dt or current_now()
    if base.tzinfo is None:
        return base.replace(tzinfo=TZ)
    return base.astimezone(TZ)


def _visible_menus(db: Session, principal: Principal) -> set[str]:
    return {page["key"] for page in xiaoju_access.pages(db, principal)}


# ---------------------------------------------------------------- 订阅配置读写
def _serialize_subscription(user_id: int, row: XiaojuProactiveSubscription | None) -> dict[str, Any]:
    if row is None:
        return {
            "user_id": user_id,
            "daily_brief_enabled": False,
            "daily_brief_hour": 8,
            "weekly_risk_enabled": False,
            "weekly_risk_weekday": 1,
            "anomaly_alert_enabled": False,
            "channel_workbench": True,
            "channel_wecom": False,
            "last_daily_sent_date": None,
            "last_weekly_sent_week": None,
            "updated_at": None,
        }
    return {
        "user_id": row.user_id,
        "daily_brief_enabled": bool(row.daily_brief_enabled),
        "daily_brief_hour": int(row.daily_brief_hour),
        "weekly_risk_enabled": bool(row.weekly_risk_enabled),
        "weekly_risk_weekday": int(row.weekly_risk_weekday),
        "anomaly_alert_enabled": bool(row.anomaly_alert_enabled),
        "channel_workbench": bool(row.channel_workbench),
        "channel_wecom": bool(row.channel_wecom),
        "last_daily_sent_date": row.last_daily_sent_date,
        "last_weekly_sent_week": row.last_weekly_sent_week,
        "updated_at": row.updated_at,
    }


def get_subscription(db: Session, user_id: int) -> dict[str, Any]:
    row = db.scalar(select(XiaojuProactiveSubscription).where(XiaojuProactiveSubscription.user_id == user_id))
    return _serialize_subscription(user_id, row)


def update_subscription(db: Session, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    hour = int(payload.get("daily_brief_hour", 8))
    weekday = int(payload.get("weekly_risk_weekday", 1))
    if not 0 <= hour <= 23:
        raise bad_request("每日早报推送小时须在 0~23 之间")
    if not 1 <= weekday <= 7:
        raise bad_request("周度风险推送周几须在 1（周一）~7（周日）之间")

    row = db.scalar(select(XiaojuProactiveSubscription).where(XiaojuProactiveSubscription.user_id == user_id))
    if row is None:
        row = XiaojuProactiveSubscription(user_id=user_id)
        db.add(row)
    row.daily_brief_enabled = bool(payload.get("daily_brief_enabled", False))
    row.daily_brief_hour = hour
    row.weekly_risk_enabled = bool(payload.get("weekly_risk_enabled", False))
    row.weekly_risk_weekday = weekday
    row.anomaly_alert_enabled = bool(payload.get("anomaly_alert_enabled", False))
    row.channel_workbench = bool(payload.get("channel_workbench", True))
    row.channel_wecom = bool(payload.get("channel_wecom", False))
    row.updated_at = utcnow()
    db.flush()
    return _serialize_subscription(user_id, row)


# ---------------------------------------------------------------- 只读模块聚合器
def _collect_collections_daily(db: Session, principal: Principal, ref_day: date) -> dict[str, Any]:
    """只读聚合昨日与本月回款进展，严格按 principal 权限隔离，禁止未核实金额按零估算。"""
    from app.services import business_workbook, collection_service, collection_workbook, workbook_metrics

    ref_month = month_of(ref_day)
    yesterday = ref_day - timedelta(days=1)
    personal = not principal.can_view_all_business
    scope_label = "仅本人负责" if personal else "全部负责人"

    wb = business_workbook.active_source(db, principal, "collections")
    if wb is not None:
        page_data = collection_workbook.page(db, wb, principal, page=1, size=100, unpaid_only=True)
        allowed = business_workbook.collection_row_scope(db, wb, principal)
        m_pay = workbook_metrics.collection_metrics(wb, ref_month, ref_day, allowed_rows=allowed)
        overall = page_data.get("overall_summary") or page_data.get("summary") or {}
        items = page_data.get("items") or []
        overdue_items = [row for row in items if row.get("overdue")]
        if personal and overall.get("count") == 0:
            return {
                "key": "collections",
                "title": "昨日/本月回款进展",
                "status": "ok",
                "scope": scope_label,
                "source": "固定经营工作簿",
                "metrics": {
                    "month_received": None,
                    "yesterday_received": None,
                    "open_count": 0,
                    "overdue_count": 0,
                },
                "highlights": ["本人名下暂无匹配回款记录，未推断全公司金额。"],
                "prompt_link": _prompt_link("帮我核查我名下最新的回款进展与预估回款明细"),
            }
        month_amt = m_pay["amount"] if m_pay.get("available") else None
        highlights = [
            f"本月已回款：{_money(month_amt)}（{m_pay.get('count', 0)} 笔 · {scope_label}）",
            f"当前未收清单 {page_data.get('total', 0)} 条，其中逾期未收 {len(overdue_items)} 条",
        ]
        for card in (page_data.get("collection_cards") or [])[:2]:
            amt = card.get("amount") if card.get("available", True) else None
            highlights.append(f"{card.get('period', '')} 预估回款：{_money(amt)}（预估计划，非实收）")
        return {
            "key": "collections",
            "title": "昨日/本月回款进展",
            "status": "warn" if overdue_items else "ok",
            "scope": scope_label,
            "source": "固定经营工作簿",
            "metrics": {
                "month_received": str(month_amt) if month_amt is not None else None,
                "month_count": int(m_pay.get("count", 0)),
                "yesterday_received": None,
                "open_count": int(page_data.get("total", 0)),
                "overdue_count": len(overdue_items),
            },
            "highlights": highlights,
            "prompt_link": _prompt_link("核对本月实收回款、预估回款及逾期未收合同清单"),
        }

    # 回退到工作台回款台账（严格经 collection_service.scoped 过滤）
    scoped_ids = collection_service.scoped(principal).with_only_columns(BizContract.id).order_by(None)
    m_start = month_range(ref=ref_day)[0]
    m_cnt, m_sum = db.execute(
        select(func.count(), func.sum(BizPayment.amount))
        .select_from(BizPayment)
        .where(BizPayment.contract_id.in_(scoped_ids), BizPayment.payment_date.between(m_start, ref_day))
    ).one()
    y_cnt, y_sum = db.execute(
        select(func.count(), func.sum(BizPayment.amount))
        .select_from(BizPayment)
        .where(BizPayment.contract_id.in_(scoped_ids), BizPayment.payment_date == yesterday)
    ).one()
    board = collection_service.board(
        db, principal, year=ref_day.year, basis="due", bucket="", keyword="",
        owner_id=None, state="open", page=1, size=100,
    )
    rows = board.get("items") or []
    overdue_rows = [r for r in rows if r.get("overdue")]
    pending_reply = [r for r in rows if r.get("pending_reply")]

    if personal and int(m_cnt or 0) == 0 and board.get("total", 0) == 0:
        return {
            "key": "collections",
            "title": "昨日/本月回款进展",
            "status": "ok",
            "scope": scope_label,
            "source": "回款台账",
            "metrics": {
                "month_received": None,
                "month_count": 0,
                "yesterday_received": None,
                "yesterday_count": 0,
                "open_count": 0,
                "overdue_count": 0,
                "pending_reply_count": 0,
            },
            "highlights": ["本人名下暂无匹配回款记录，未推断全公司金额。"],
            "prompt_link": _prompt_link("查一下我名下可见的回款情况与未收合同"),
        }

    m_val = m_sum or ZERO
    y_val = y_sum or ZERO
    highlights = [
        f"昨日（{yesterday.isoformat()}）实收：{_money(y_val)}（{int(y_cnt or 0)} 笔）",
        f"本月累计实收：{_money(m_val)}（{int(m_cnt or 0)} 笔 · {scope_label}）",
        f"未收明细 {board.get('total', 0)} 条，逾期未收 {len(overdue_rows)} 条，催办待回复 {len(pending_reply)} 条",
    ]
    return {
        "key": "collections",
        "title": "昨日/本月回款进展",
        "status": "warn" if (overdue_rows or pending_reply) else "ok",
        "scope": scope_label,
        "source": "回款台账",
        "metrics": {
            "month_received": str(m_val),
            "month_count": int(m_cnt or 0),
            "yesterday_received": str(y_val),
            "yesterday_count": int(y_cnt or 0),
            "open_count": int(board.get("total", 0)),
            "overdue_count": len(overdue_rows),
            "pending_reply_count": len(pending_reply),
        },
        "highlights": highlights,
        "prompt_link": _prompt_link("核对本月实收回款并列出当前逾期未收与待回复催办明细"),
    }


def _collect_operations_daily(db: Session, principal: Principal, ref_month: str) -> dict[str, Any]:
    """只读聚合当前账号可见运营任务、逾期与待审核事项。"""
    from app.services import operations_plans

    plan = operations_plans.monthly(db, principal, month=ref_month)
    stats = plan.get("stats") or {}
    items = plan.get("items") or []
    review_inbox = plan.get("review_inbox") or []

    own_open = [
        r for r in items
        if r.get("owner_id") == principal.id and r.get("approval_status") == "approved" and r.get("status") != "done"
    ]
    overdue_items = [
        r for r in items
        if r.get("approval_status") == "approved" and r.get("status") != "done" and r.get("overdue")
    ]
    blocked_items = [
        r for r in items
        if r.get("approval_status") == "approved" and r.get("status") == "blocked"
    ]

    highlights = [
        f"{ref_month} 生效运营任务 {stats.get('total', 0)} 项：已完成 {stats.get('done', 0)} 项，"
        f"未完成 {stats.get('pending', 0)} 项（本人负责 {len(own_open)} 项）",
        f"当前逾期 {stats.get('overdue', 0)} 项，受阻 {len(blocked_items)} 项，待本人审核 {len(review_inbox)} 项",
    ]
    for row in overdue_items[:3]:
        highlights.append(
            f"逾期：{row.get('project_name', '')} / {row.get('title', '')}（负责人 {row.get('owner_name', '未指定')}，截止 {row.get('due_date') or '未设'}）"
        )
    return {
        "key": "operations",
        "title": "待处理运营任务与逾期提醒",
        "status": "warn" if (overdue_items or blocked_items or review_inbox) else "ok",
        "scope": f"{ref_month} 月度计划",
        "source": "运营项目",
        "metrics": {
            "total": int(stats.get("total", 0)),
            "done": int(stats.get("done", 0)),
            "pending": int(stats.get("pending", 0)),
            "own_open": len(own_open),
            "overdue": int(stats.get("overdue", 0)),
            "blocked": len(blocked_items),
            "review_inbox": len(review_inbox),
        },
        "highlights": highlights,
        "prompt_link": _prompt_link(f"列出 {ref_month} 月我可见的逾期运营任务、受阻事项以及待我审核的任务清单"),
    }


def _collect_approvals_and_followups(db: Session, principal: Principal, visible_menus: set[str]) -> dict[str, Any]:
    """只读聚合本人未读通知、在途审批单与（若可见）重点项目跟进预警。"""
    from app.api.notify import unread_count

    unread = int(unread_count(db, principal) or 0)
    approvals = db.scalars(
        select(SyncWecomApproval)
        .where(SyncWecomApproval.applicant_userid == principal.user.wecom_userid)
        .order_by(SyncWecomApproval.apply_time.desc(), SyncWecomApproval.id.desc())
        .limit(30)
    ).all()
    in_flight = [a for a in approvals if a.status == 1]
    failed_reg = [a for a in approvals if a.dispatch_status == 2]

    highlights = [
        f"本人站内未读通知 {unread} 条",
        f"本人提交的审批中 {len(in_flight)} 单，登记失败待人工核对 {len(failed_reg)} 单",
    ]
    key_alert_count = 0
    key_unreported = 0
    if "market" in visible_menus:
        from app.services import market_service

        board = market_service.key_board(db, principal, is_key=True)
        ms = board.get("summary") or {}
        key_alert_count = int(ms.get("alert_count", 0))
        key_unreported = int(ms.get("unreported", 0))
        highlights.append(
            f"重点项目可见 {ms.get('count', 0)} 项：看板预警 {key_alert_count} 项，本周未反馈 {key_unreported} 项"
        )

    return {
        "key": "approvals_followups",
        "title": "在途待审批与跟进事项",
        "status": "warn" if (failed_reg or key_alert_count or in_flight) else "ok",
        "scope": "本人及可见项目",
        "source": "审批与工作台跟进",
        "metrics": {
            "unread_notifications": unread,
            "in_flight_approvals": len(in_flight),
            "failed_dispatch_approvals": len(failed_reg),
            "key_project_alerts": key_alert_count,
            "key_project_unreported": key_unreported,
        },
        "highlights": highlights,
        "prompt_link": _prompt_link("汇总我当前在途审批、登记异常单据及重点项目待跟进预警"),
    }


def _collect_hikvision_daily(db: Session, principal: Principal) -> dict[str, Any] | None:
    """仅对有权查看海康巡检的账号只读聚合离线设备异常；无权则严格返回 None。"""
    from app.services import hikvision_monitor

    try:
        hikvision_monitor.require_view(db, principal)
    except BizError:
        return None

    data = hikvision_monitor.overview(db, principal)
    feeds = data.get("feeds") or {}
    cam_off = (feeds.get("camera") or {}).get("offline")
    enc_off = (feeds.get("encoder") or {}).get("offline")
    unrec_total = (feeds.get("unrecorded") or {}).get("total")
    regions = data.get("regions") or []

    has_issue = any((v or 0) > 0 for v in (cam_off, enc_off, unrec_total))
    highlights = [
        f"监控点离线：{cam_off if cam_off is not None else '待更新'} 个｜"
        f"编码设备离线：{enc_off if enc_off is not None else '待更新'} 个｜"
        f"在线未录制：{unrec_total if unrec_total is not None else '待更新'} 个"
    ]
    for reg in regions[:3]:
        highlights.append(
            f"重点区域 {reg.get('name', '未分配')}：监控离线 {reg.get('camera', 0)} / 录像机离线 {reg.get('encoder', 0)} / 未录制 {reg.get('unrecorded', 0)}"
        )

    return {
        "key": "hikvision",
        "title": "海康离线异常告警",
        "status": "warn" if has_issue else "ok",
        "scope": "已授权巡检范围",
        "source": "海康视频巡检",
        "metrics": {
            "camera_offline": cam_off,
            "encoder_offline": enc_off,
            "unrecorded": unrec_total,
            "pending_unverified": int(data.get("pending", 0)),
        },
        "highlights": highlights,
        "prompt_link": _prompt_link("查询海康巡检当前离线设备明细，按区域列出最优先排查的学校与点位"),
    }


# ---------------------------------------------------------------- 每日早报生成
def generate_daily_brief(
    db: Session,
    principal: Principal,
    *,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """按当前用户权限纯只读生成每日早报。"""
    xiaoju_access.require_access(principal)
    ref_dt = _as_tz(now_dt)
    ref_day = ref_dt.date()
    ref_month = month_of(ref_day)
    visible = _visible_menus(db, principal)

    sections: list[dict[str, Any]] = []
    included_modules: list[str] = []
    skipped_modules: list[str] = []
    suggestions: list[str] = []

    # 1. 回款进展（仅 collections 菜单可见）
    if principal.has_menu("collections"):
        try:
            sec = _collect_collections_daily(db, principal, ref_day)
            sections.append(sec)
            included_modules.append("collections")
            if (sec["metrics"].get("overdue_count") or 0) > 0:
                suggestions.append(f"优先核对 {sec['metrics']['overdue_count']} 条逾期未收回款合同，复核预计到账日期与跟进情况。")
            elif (sec["metrics"].get("pending_reply_count") or 0) > 0:
                suggestions.append(f"跟进 {sec['metrics']['pending_reply_count']} 条待回复的回款催办记录。")
        except Exception:  # noqa: BLE001
            log.exception("daily brief collections failed for user %s", principal.id)
            sections.append({
                "key": "collections",
                "title": "昨日/本月回款进展",
                "status": "error",
                "scope": "回款模块",
                "source": "回款台账",
                "metrics": {},
                "highlights": ["回款数据暂时无法核实，请稍后在工作台查看。"],
                "prompt_link": _prompt_link("重新帮我核查本月回款进展"),
            })
    else:
        skipped_modules.append("collections")

    # 2. 运营任务与逾期提醒（仅 operations 菜单可见）
    if principal.has_menu("operations"):
        try:
            sec = _collect_operations_daily(db, principal, ref_month)
            sections.append(sec)
            included_modules.append("operations")
            m = sec["metrics"]
            if m.get("review_inbox", 0) > 0:
                suggestions.append(f"优先处理 {m['review_inbox']} 项待本人审核的运营任务，避免卡住执行节点。")
            if m.get("overdue", 0) > 0:
                suggestions.append(f"重点督办 {m['overdue']} 项逾期运营任务，核对最新进展或补充延期原因。")
            if m.get("blocked", 0) > 0:
                suggestions.append(f"协调推进 {m['blocked']} 项受阻运营事项，明确阻塞解除时间。")
        except Exception:  # noqa: BLE001
            log.exception("daily brief operations failed for user %s", principal.id)
            sections.append({
                "key": "operations",
                "title": "待处理运营任务与逾期提醒",
                "status": "error",
                "scope": ref_month,
                "source": "运营项目",
                "metrics": {},
                "highlights": ["运营任务暂时无法核实，请稍后重试。"],
                "prompt_link": _prompt_link(f"重新帮我查看 {ref_month} 月运营任务与待办"),
            })
    else:
        skipped_modules.append("operations")

    # 3. 在途审批与跟进事项（本人通知 + 审批 + 可见重点项目）
    try:
        sec = _collect_approvals_and_followups(db, principal, visible)
        sections.append(sec)
        included_modules.append("approvals_followups")
        if "market" in visible:
            included_modules.append("market")
        else:
            skipped_modules.append("market")
        m = sec["metrics"]
        if m.get("failed_dispatch_approvals", 0) > 0:
            suggestions.append(f"核对 {m['failed_dispatch_approvals']} 单登记失败待人工处理的审批回执，防止漏登或重复记账。")
        if m.get("key_project_alerts", 0) > 0:
            suggestions.append(f"关注 {m['key_project_alerts']} 项看板预警的重点项目，督促更新节点进展。")
    except Exception:  # noqa: BLE001
        log.exception("daily brief approvals failed for user %s", principal.id)

    # 4. 海康离线异常告警（仅具备海康巡检查看权限）
    try:
        hik_sec = _collect_hikvision_daily(db, principal)
        if hik_sec is not None:
            sections.append(hik_sec)
            included_modules.append("hikvision")
            cam_off = hik_sec["metrics"].get("camera_offline") or 0
            enc_off = hik_sec["metrics"].get("encoder_offline") or 0
            if cam_off > 0 or enc_off > 0:
                suggestions.append(f"排查海康巡检离线异常（监控点 {cam_off} 个、编码设备 {enc_off} 个），优先定位高发区域。")
        else:
            skipped_modules.append("hikvision")
    except Exception:  # noqa: BLE001
        log.exception("daily brief hikvision failed for user %s", principal.id)

    if not suggestions:
        suggestions.append("当前授权范围内暂无紧急逾期或告警，建议按计划推进今日重点事项并及时更新项目进展。")

    title = f"小聚每日早报 · {ref_day.isoformat()}"
    deep_link = _prompt_link(f"核查 {ref_day.isoformat()} 每日早报重点待办")

    # 结构化一句话摘要
    summary_bits = []
    for sec in sections:
        if sec["highlights"]:
            summary_bits.append(f"【{sec['title']}】{sec['highlights'][0]}")
    summary = "；".join(summary_bits)[:360] or f"{ref_day.isoformat()} 每日只读早报已生成。"

    # 渲染 Markdown 正文
    md_lines = [
        f"## {title}",
        f"> 生成时间：{ref_dt.strftime('%Y-%m-%d %H:%M')} · 仅汇总 **{principal.user.name}** 当前已授权模块（100% 只读聚合，未执行任何业务写入）",
        "",
    ]
    for sec in sections:
        md_lines.append(f"### {sec['title']}")
        for item in sec["highlights"]:
            md_lines.append(f"- {item}")
        md_lines.append(f"- [在小聚中深入核查]({sec['prompt_link']})")
        md_lines.append("")
    md_lines.append("### 今日重点建议")
    for idx, tip in enumerate(suggestions[:5], start=1):
        md_lines.append(f"{idx}. {tip}")
    md_lines.extend(["", f"[打开小聚继续处理今日早报]({deep_link})"])

    return {
        "kind": "daily",
        "date": ref_day.isoformat(),
        "generated_at": ref_dt.isoformat(),
        "user_id": principal.id,
        "title": title,
        "summary": summary,
        "sections": sections,
        "suggestions": suggestions[:5],
        "visible_modules": included_modules,
        "skipped_modules": skipped_modules,
        "deep_link": deep_link,
        "markdown": "\n".join(md_lines),
        "read_only": True,
    }


# ---------------------------------------------------------------- 周度风险红黄榜生成
def generate_weekly_risk_review(
    db: Session,
    principal: Principal,
    *,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """按当前用户权限纯只读聚合本周风险红黄榜（项目延期、高账龄/低回款、临期合同、异常工单、海康离线）。"""
    xiaoju_access.require_access(principal)
    ref_dt = _as_tz(now_dt)
    ref_day = ref_dt.date()
    ref_week = week_no(ref_day)
    w_start, w_end = week_range(ref=ref_day)
    ref_month = month_of(ref_day)
    visible = _visible_menus(db, principal)

    red_list: list[dict[str, Any]] = []
    yellow_list: list[dict[str, Any]] = []
    included_modules: list[str] = []
    skipped_modules: list[str] = []

    def add_risk(level: Literal["red", "yellow"], module: str, name: str, owner: str, reason: str, suggestion: str,
                 amount: str | None = None) -> None:
        item = {
            "level": level,
            "module": module,
            "name": name,
            "owner": owner or "未指定",
            "reason": reason,
            "suggestion": suggestion,
            "amount": amount,
        }
        (red_list if level == "red" else yellow_list).append(item)

    # 1. 本周重点项目延期风险
    if "market" in visible:
        try:
            from app.services import market_service

            board = market_service.key_board(db, principal, is_key=True)
            included_modules.append("market")
            for proj in board.get("projects") or []:
                delayed = int(proj.get("delayed_nodes") or 0)
                if delayed >= 2 or (proj.get("alert") and delayed >= 1):
                    add_risk(
                        "red", "重点项目", proj.get("name") or proj.get("project_code", ""),
                        proj.get("market_owner_name") or proj.get("owner_name") or "未分配",
                        f"存在 {delayed} 个节点延期" + ("且触发看板预警" if proj.get("alert") else ""),
                        "核对延期节点瓶颈并重排纠偏计划",
                    )
                elif proj.get("alert") or not proj.get("reported_this_week"):
                    reasons = []
                    if proj.get("alert"):
                        reasons.append("看板预警")
                    if not proj.get("reported_this_week"):
                        reasons.append("本周未反馈")
                    add_risk(
                        "yellow", "重点项目", proj.get("name") or proj.get("project_code", ""),
                        proj.get("market_owner_name") or proj.get("owner_name") or "未分配",
                        "、".join(reasons),
                        "补充本周项目推进反馈与风险说明",
                    )
        except Exception:  # noqa: BLE001
            log.exception("weekly risk market failed for user %s", principal.id)
    else:
        skipped_modules.append("market")

    # 2. 运营项目任务逾期与受阻风险
    if principal.has_menu("operations"):
        try:
            from app.services import operations_plans

            plan = operations_plans.monthly(db, principal, month=ref_month)
            included_modules.append("operations")
            for row in plan.get("items") or []:
                if row.get("approval_status") != "approved" or row.get("status") == "done":
                    continue
                label = f"{row.get('project_name', '')} / {row.get('title', '')}"
                if row.get("overdue"):
                    add_risk(
                        "red", "运营任务", label, row.get("owner_name") or "未分配",
                        f"已逾期（截止 {row.get('due_date') or '未设'}）",
                        "核实完成障碍并补充真实延期原因",
                    )
                elif row.get("status") == "blocked":
                    add_risk(
                        "yellow", "运营任务", label, row.get("owner_name") or "未分配",
                        "任务受阻待协调",
                        "明确受阻原因及需要协调的跨部门支持",
                    )
        except Exception:  # noqa: BLE001
            log.exception("weekly risk operations failed for user %s", principal.id)
    else:
        skipped_modules.append("operations")

    # 3. 高账龄应收 & 低回款合同风险（仅 collections 菜单可见）
    if principal.has_menu("collections"):
        try:
            from app.services import collection_service

            included_modules.append("collections")
            board = collection_service.board(
                db, principal, year=ref_day.year, basis="due", bucket="", keyword="",
                owner_id=None, state="open", page=1, size=100,
            )
            for row in board.get("items") or []:
                due_on = row.get("due_on")
                if isinstance(due_on, str):
                    try:
                        due_on = date.fromisoformat(due_on)
                    except ValueError:
                        due_on = None
                aging_days = (ref_day - due_on).days if isinstance(due_on, date) and due_on < ref_day else 0
                out_amt = row.get("outstanding")
                name = f"{row.get('contract_name') or row.get('contract_no') or '合同'}（{row.get('label') or '未收款'}）"
                if aging_days >= 30:
                    add_risk(
                        "red", "高账龄应收", name, row.get("owner_name") or "未分配",
                        f"逾期 {aging_days} 天未收（到期 {due_on.isoformat()}）",
                        "复核甲方付款审批节点与催收安排",
                        amount=_money(out_amt),
                    )
                elif aging_days > 0 or row.get("pending_reply"):
                    reason = f"逾期 {aging_days} 天未收" if aging_days > 0 else "回款催办待回复"
                    add_risk(
                        "yellow", "应收跟进", name, row.get("owner_name") or "未分配",
                        reason,
                        "更新预计到账日期及跟进记录",
                        amount=_money(out_amt),
                    )

            # 扫描签订超过 90 天且回款率 < 30% 的低回款在履约合同
            contracts = db.scalars(
                collection_service.scoped(principal).where(BizContract.sign_date <= ref_day - timedelta(days=90))
            ).all()
            if contracts:
                paid_map = collection_service._payments(db, [c.id for c in contracts])
                for c in contracts:
                    if not c.amount or c.amount <= ZERO:
                        continue
                    paid = paid_map.get(c.id, ZERO)
                    rate = paid / c.amount
                    if rate < Decimal("0.30") and c.amount - paid > ZERO:
                        add_risk(
                            "yellow", "低回款合同", c.name or c.contract_no,
                            "",
                            f"签订于 {c.sign_date.isoformat()}，当前回款率 {rate * 100:.1f}%",
                            "核对合同履约验收进度与开票收款计划",
                            amount=_money(c.amount - paid),
                        )
        except Exception:  # noqa: BLE001
            log.exception("weekly risk collections failed for user %s", principal.id)
    else:
        skipped_modules.append("collections")

    # 4. 临期合同付款节点 / 在建项目临期风险（仅 contracts 菜单可见）
    if principal.has_menu("contracts"):
        try:
            from app.services import business_record_access, project_service

            included_modules.append("contracts")
            horizon = ref_day + timedelta(days=14)
            contracts = db.scalars(
                select(BizContract)
                .where(
                    BizContract.is_deleted.is_(False),
                    BizContract.status == 1,
                    business_record_access.owner_scope(BizContract.owner_id, principal),
                )
                .options(selectinload(BizContract.plans))
            ).all()
            for c in contracts:
                for plan_item in c.plans:
                    if (
                        plan_item.due_date
                        and ref_day <= plan_item.due_date <= horizon
                        and (plan_item.amount or ZERO) > (plan_item.received_amount or ZERO)
                    ):
                        gap = (plan_item.amount or ZERO) - (plan_item.received_amount or ZERO)
                        add_risk(
                            "yellow", "临期合同节点",
                            f"{c.name or c.contract_no} · {plan_item.stage_name}",
                            "",
                            f"将于 {plan_item.due_date.isoformat()} 到期（14 天内）",
                            "提前确认验收资料与开票回款准备",
                            amount=_money(gap),
                        )
            # 可见在建项目临期未结项
            due_projects = db.scalars(
                project_service.visible_query(principal).where(
                    BizProject.status.in_((1, 2)),
                    BizProject.plan_end_date.is_not(None),
                    BizProject.plan_end_date <= horizon,
                )
            ).all()
            for proj in due_projects:
                is_past = proj.plan_end_date < ref_day
                add_risk(
                    "red" if is_past else "yellow",
                    "临期项目履约",
                    proj.name,
                    proj.owner.name if proj.owner else "未分配",
                    f"计划完工日 {proj.plan_end_date.isoformat()}（{'已超期未结项' if is_past else '14 天内临期'}）",
                    "核对验收条件与合同履约节点",
                )
        except Exception:  # noqa: BLE001
            log.exception("weekly risk contracts failed for user %s", principal.id)
    else:
        skipped_modules.append("contracts")

    # 5. 异常客服工单风险（仅 service 菜单可见）
    if principal.has_menu("service"):
        try:
            from app.services import cs_service

            included_modules.append("service")
            open_tickets = cs_service.list_tickets(db, None, None, None, None, None, 1, 100, only_open=True)
            for item in open_tickets.get("items") or []:
                created_at = item.get("created_at")
                if isinstance(created_at, str):
                    try:
                        created_at = datetime.fromisoformat(created_at)
                    except ValueError:
                        created_at = None
                if isinstance(created_at, datetime):
                    created_tz = created_at.replace(tzinfo=TZ) if created_at.tzinfo is None else created_at.astimezone(TZ)
                    hours = (ref_dt - created_tz).total_seconds() / 3600
                else:
                    hours = 0.0
                label = f"{item.get('ticket_no') or item.get('id')} · {item.get('customer_name') or '客户'}（{item.get('category') or '工单'}）"
                if hours >= 72:
                    add_risk("red", "异常工单", label, item.get("handler_name") or "客服部",
                             f"已滞留 {int(hours)} 小时未关闭", "升级排查并向客户同步处置进度")
                elif hours >= 24:
                    add_risk("yellow", "异常工单", label, item.get("handler_name") or "客服部",
                             f"已超过 {int(hours)} 小时未解决", "跟进排查定位根因")
        except Exception:  # noqa: BLE001
            log.exception("weekly risk service failed for user %s", principal.id)
    else:
        skipped_modules.append("service")

    # 6. 海康持续离线风险（若可见）
    try:
        hik = _collect_hikvision_daily(db, principal)
        if hik is not None:
            included_modules.append("hikvision")
            cam_off = hik["metrics"].get("camera_offline") or 0
            enc_off = hik["metrics"].get("encoder_offline") or 0
            if enc_off > 0 or cam_off >= 5:
                add_risk("red", "海康巡检", "校园视频设备离线异常", "技术服务部",
                         f"监控点离线 {cam_off} 个、编码设备离线 {enc_off} 个", "优先排查录像机供电与校园网络链路")
            elif cam_off > 0:
                add_risk("yellow", "海康巡检", "校园视频点位离线", "技术服务部",
                         f"监控点离线 {cam_off} 个", "安排区域维护人员现场核查")
        else:
            skipped_modules.append("hikvision")
    except Exception:  # noqa: BLE001
        log.exception("weekly risk hikvision failed for user %s", principal.id)

    title = f"小聚周度风险红黄榜 · {ref_week}"
    deep_link = _prompt_link(f"拆解 {ref_week} 周度风险红黄榜与跟进计划")
    summary = (
        f"{ref_week}（{w_start.isoformat()}~{w_end.isoformat()}）共识别高风险红榜 {len(red_list)} 项、"
        f"关注黄榜 {len(yellow_list)} 项（基于 {principal.user.name} 已授权模块只读聚合）。"
    )

    md_lines = [
        f"## {title}",
        f"> 周期：{w_start.isoformat()} ~ {w_end.isoformat()} · 生成时间：{ref_dt.strftime('%Y-%m-%d %H:%M')} · 100% 只读聚合",
        "",
        f"### 红榜 · 高风险事项（{len(red_list)} 项）",
    ]
    if red_list:
        for item in red_list[:15]:
            amt_part = f"｜涉及 {item['amount']}" if item.get("amount") else ""
            md_lines.append(f"- **[{item['module']}] {item['name']}**：{item['reason']}{amt_part} → {item['suggestion']}")
    else:
        md_lines.append("- 本周授权范围内暂无红榜高风险事项。")

    md_lines.extend(["", f"### 黄榜 · 重点关注事项（{len(yellow_list)} 项）"])
    if yellow_list:
        for item in yellow_list[:15]:
            amt_part = f"｜涉及 {item['amount']}" if item.get("amount") else ""
            md_lines.append(f"- **[{item['module']}] {item['name']}**：{item['reason']}{amt_part} → {item['suggestion']}")
    else:
        md_lines.append("- 本周授权范围内暂无黄榜预警事项。")

    md_lines.extend(["", f"[打开小聚深度拆解本周风险红黄榜]({deep_link})"])

    return {
        "kind": "weekly",
        "week": ref_week,
        "week_start": w_start.isoformat(),
        "week_end": w_end.isoformat(),
        "generated_at": ref_dt.isoformat(),
        "user_id": principal.id,
        "title": title,
        "summary": summary,
        "red_list": red_list[:30],
        "yellow_list": yellow_list[:30],
        "counts": {"red": len(red_list), "yellow": len(yellow_list)},
        "visible_modules": included_modules,
        "skipped_modules": skipped_modules,
        "deep_link": deep_link,
        "markdown": "\n".join(md_lines),
        "read_only": True,
    }


# ---------------------------------------------------------------- 安全渠道派发与定时调度
def deliver_report_to_user(
    db: Session,
    user: SysUser,
    report: dict[str, Any],
    *,
    channel_workbench: bool = True,
    channel_wecom: bool = False,
    ref_id: str | None = None,
) -> dict[str, Any]:
    """将只读简报安全派发给指定用户本人：复用 notify_service；企微仅 live 启用且出错自动降级。"""
    msg_type = MSG_DAILY_BRIEF if report.get("kind") == "daily" else MSG_WEEKLY_RISK
    title = str(report.get("title") or "小聚主动巡检简报")[:120]
    content = str(report.get("markdown") or report.get("summary") or "")
    link = str(report.get("deep_link") or "/xiaoju")
    ref_key = ref_id or f"{report.get('kind', 'daily')}:{report.get('date') or report.get('week') or 'manual'}:{user.id}"

    workbench_sent = False
    wecom_sent = False
    wecom_degraded = False
    wecom_note = "disabled"

    if channel_workbench:
        rows = notify_service.send(
            db, [user], msg_type, title, content,
            link=link, ref_type=REF_PROACTIVE, ref_id=ref_key, wecom=False,
        )
        workbench_sent = any(r.channel == "inapp" and r.send_status == 1 for r in rows)

    if channel_wecom:
        if settings.source_mode("wecom") != "live":
            wecom_note = "skipped_non_live"
        else:
            try:
                with db.begin_nested():
                    wecom_row = SysNotify(
                        user_id=user.id,
                        channel="wecom_app",
                        msg_type=msg_type,
                        title=title,
                        content=content,
                        link=link,
                        ref_type=REF_PROACTIVE,
                        ref_id=ref_key,
                        send_status=0,
                    )
                    db.add(wecom_row)
                    db.flush()
                    notify_service._deliver(db, [wecom_row], "markdown")
                    wecom_sent = wecom_row.send_status == 1
                    if not wecom_sent:
                        wecom_degraded = True
                        wecom_note = wecom_row.error_msg or "wecom_delivery_failed"
                        log.warning(
                            "xiaoju proactive wecom degraded for user %s: %s",
                            user.id,
                            wecom_note,
                        )
                    else:
                        wecom_note = "sent"
            except Exception as exc:  # noqa: BLE001
                wecom_degraded = True
                wecom_note = str(exc)[:200]
                log.exception("xiaoju proactive wecom dispatch error for user %s", user.id)

    return {
        "workbench_sent": workbench_sent,
        "wecom_sent": wecom_sent,
        "wecom_degraded": wecom_degraded,
        "wecom_note": wecom_note,
    }


def run_scheduled_proactive_dispatch(
    db: Session,
    mode: Literal["daily", "weekly"] = "daily",
    now: datetime | None = None,
) -> dict[str, Any]:
    """扫描订阅表，按时段与防重发标记逐用户安全派发每日早报或周度风险红黄榜。"""
    if mode not in {"daily", "weekly"}:
        raise bad_request("mode 仅支持 daily 或 weekly")

    ref_dt = _as_tz(now)
    ref_day_str = ref_dt.date().isoformat()
    ref_week_str = week_no(ref_dt.date())
    ref_hour = ref_dt.hour
    ref_weekday = ref_dt.isoweekday()

    if mode == "daily":
        stmt = select(XiaojuProactiveSubscription).where(
            XiaojuProactiveSubscription.daily_brief_enabled.is_(True),
            XiaojuProactiveSubscription.daily_brief_hour == ref_hour,
            or_(
                XiaojuProactiveSubscription.last_daily_sent_date.is_(None),
                XiaojuProactiveSubscription.last_daily_sent_date != ref_day_str,
            ),
        )
    else:
        stmt = select(XiaojuProactiveSubscription).where(
            XiaojuProactiveSubscription.weekly_risk_enabled.is_(True),
            XiaojuProactiveSubscription.weekly_risk_weekday == ref_weekday,
            or_(
                XiaojuProactiveSubscription.last_weekly_sent_week.is_(None),
                XiaojuProactiveSubscription.last_weekly_sent_week != ref_week_str,
            ),
        )

    subs = db.scalars(stmt.order_by(XiaojuProactiveSubscription.id.asc())).all()
    matched = len(subs)
    sent = 0
    skipped = 0
    failed = 0
    wecom_degraded = 0

    for sub in subs:
        try:
            user = db.get(SysUser, sub.user_id)
            if not user or user.status != 1 or user.is_deleted or not user.workbench_enabled:
                skipped += 1
                continue
            principal = build_principal(user)
            if not xiaoju_access.can_access(principal) or not principal.has_section("workspace", "xiaoju_governance"):
                skipped += 1
                continue
            if not sub.channel_workbench and not sub.channel_wecom:
                skipped += 1
                continue

            if mode == "daily":
                report = generate_daily_brief(db, principal, now_dt=ref_dt)
                ref_id = f"daily:{ref_day_str}:{user.id}"
            else:
                report = generate_weekly_risk_review(db, principal, now_dt=ref_dt)
                ref_id = f"weekly:{ref_week_str}:{user.id}"

            delivery = deliver_report_to_user(
                db,
                user,
                report,
                channel_workbench=bool(sub.channel_workbench),
                channel_wecom=bool(sub.channel_wecom),
                ref_id=ref_id,
            )
            if delivery["wecom_degraded"]:
                wecom_degraded += 1

            if mode == "daily":
                sub.last_daily_sent_date = ref_day_str
            else:
                sub.last_weekly_sent_week = ref_week_str
            sub.updated_at = utcnow()
            db.commit()
            sent += 1
        except Exception:  # noqa: BLE001
            db.rollback()
            failed += 1
            log.exception("scheduled proactive dispatch failed for user %s (mode=%s)", sub.user_id, mode)

    label = "每日早报" if mode == "daily" else "周度风险红黄榜"
    return {
        "mode": mode,
        "run_date": ref_day_str,
        "run_week": ref_week_str,
        "matched": matched,
        "sent": sent,
        "skipped": skipped,
        "failed": failed,
        "wecom_degraded": wecom_degraded,
        "rows": sent,
        "status": "partial" if (failed > 0 or wecom_degraded > 0) and sent > 0 else ("failed" if failed > 0 and sent == 0 else "success"),
        "message": f"小聚主动{label}：匹配 {matched} 人，成功派发 {sent} 人，跳过 {skipped} 人，失败 {failed} 人，企微降级 {wecom_degraded} 人",
    }
