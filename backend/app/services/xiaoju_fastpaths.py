"""小聚高频只读确定性快路径：严格遵循 Principal 权限与原业务接口回执，零幻觉即时作答。

覆盖 4 类高频场景：
1. 我的待办与待审批聚合查询；
2. 车辆管理本月概况与费用快查（调用 vehicles.dashboard）；
3. 运营重点项目进度 / 逾期排行快查（调用 operations.list_operations）；
4. 今日 / 本月考勤异常或海康视频巡检告警概览快查（调用 hr.summary / hr.exceptions / hikvision_monitor.dashboard）。
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import Decimal
import re

from app.core.db import SessionLocal
from app.core.response import BizError
from app.core.timeutil import TZ, month_range, prev_month, today
from app.services import operations_scope, xiaoju_business as business

# 含以下写操作、复杂分析、特定对象或导出意图时，一律交回正常 Pi Agent 处理。
_COMPLEX_OR_WRITE_RE = re.compile(
    r"新增|新建|创建|登记|录入|修改|更新|编辑|删除|撤销|取消|驳回|退回|通过|同意|拒绝|审批通过|"
    r"导出|下载|生成|制作|画图|图表|可视化|报表|ppt|word|excel|xlsx|pdf|docx|"
    r"提醒|通知|催办|发送|发给|发到|安排|派单|布置|同步|拉取|导入|上传|归档|认领|接单|"
    r"建档|整理|核对单|规则|模板|对比|同比|环比|趋势|分析原因|为什么|怎么解决|如何处理|"
    r"企微|企业微信",
    re.I,
)
_PLATE_RE = re.compile(r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][A-Z0-9]{4,5}", re.I)

_TODO_APPROVAL_RE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|汇总|查看|列出|梳理|盘点)?"
    r"(?:(?:今天|今日|当前|现在)?(?:我|我的|本人)?|(?:我|我的|本人)(?:今天|今日|当前|现在))"
    r"(?:名下)?(?:的|最需要优先跟进的|优先跟进的|全部|所有)?"
    r"(?:(?:运营(?:任务|待办)|工作待办|待办)(?:事项|任务|清单)?(?:和|与|及|、)?(?:待)?审批(?:进度|单|事项)?"
    r"|(?:待)?审批(?:和|与|及|、)?(?:运营|工作)?待办(?:事项|任务|清单)?"
    r"|(?:运营|工作)?待办(?:事项|任务|清单|汇总|概览|有哪些|有多少|情况)?"
    r"|(?:待)?审批(?:进度|状态|列表|汇总|概览|有哪些|有多少|情况)?"
    r"|优先跟进什么|有什么要办(?:的)?|今天要办什么)$"
)

_VEHICLE_MONTH_RE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|汇总|统计|查看|核对)?"
    r"(?:本月|这个月|当月)?(?:公司|部门|我的|我能查看的)?(?:车辆(?:管理)?|车队|用车)"
    r"(?:本月|这个月|当月)?(?:的)?"
    r"(?:概况|概览|汇总|统计|情况|费用|花费|支出|油费|加油|保养|年检|保险|里程|提醒|状态|和|与|及|、)+"
    r"(?:怎么样|如何|是多少|有多少|有哪些)?$"
)

_OPS_RANKING_RE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|汇总|统计|查看|列出|盘点)?"
    r"(?:当前|目前|现在|本月|这个月)?(?:所有|全部|各个|各)?(?:运营(?:重点)?项目|重点运营项目|运营月度任务)(?:的)?"
    r"(?:进度|完成率|逾期|延期|风险|受阻|任务)?(?:和|与|及|、|/)?"
    r"(?:进度|完成率|逾期|延期|风险|受阻|任务)?(?:排行|排名|榜单|top|最多|情况排行|概览排行|盘点)$",
    re.I,
)

_ATTENDANCE_EXC_RE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|汇总|统计|查看|列出)?"
    r"(?P<when>今天|今日|本月|这个月|当月|上月|上个月)?(?:的)?(?:公司|部门|我的)?考勤"
    r"(?:异常|迟到|早退|缺卡|旷工|情况|汇总|概览|统计)+(?:和|与|及|、|情况|概览|汇总|统计|有多少|有哪些)*$"
)

_PATROL_ALERT_RE = re.compile(
    r"^(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查查|看一下|查下|看看|查询|汇总|统计|查看|列出)?"
    r"(?:今天|今日|当前|现在|目前)?(?:的)?(?:海康)?(?:视频|设备|离线|监控)?巡检"
    r"(?:离线|异常|告警|报警|预警|状态|情况|概览|概况|汇总)+(?:情况|概览|概况|汇总|统计|有哪些|有多少)*$"
)

_STATUS_LABELS = {"active": "进行中", "completed": "已完成", "paused": "已暂停"}
_SCOPE_LABELS = {"self": "本人范围", "dept": "本部门范围", "all": "全公司范围"}
_FEED_STATE_LABELS = {"ok": "正常", "stale": "数据已过期", "waiting": "等待采集器上报", "failed": "采集失败", "archive": "归档快照"}


def _clean(message: str) -> str:
    return re.sub(r"[\s，,。？！!?:：；;]+", "", (message or "").strip())


def _cell(value, limit: int = 80) -> str:
    text = " ".join(str(value or "").split()).replace("|", "｜").replace("<", "＜").replace(">", "＞")
    return text if len(text) <= limit else text[:limit] + "…"


def _money(value) -> str:
    if value is None:
        return "0.00 元"
    return f"{Decimal(str(value)):,.2f} 元"


def _read_full(tools, p, operation_id: str, request: dict | None = None) -> tuple[dict, str]:
    receipt = tools.business.execute(operation_id, request or {})
    if receipt.get("data_truncated") and receipt.get("result_id"):
        receipt = business.read_result(receipt["result_id"], p.id, full=True)
    if not receipt.get("ok"):
        raise BizError(40001, receipt.get("message") or "业务回执不完整")
    return receipt.get("data"), receipt.get("data_mode") or "local"


def _append_link(tools, label: str, path: str) -> None:
    if not any(item.get("path") == path for item in tools.links):
        tools.links.append({"label": label, "path": path})


def _mock_note(modes: set[str]) -> str:
    return "\n\n注：本次结果包含演示环境数据。" if "mock" in modes else ""


# ---------- (a) 我的待办与待审批聚合查询 ----------
def _todo_and_approvals(p, tools) -> str:
    modes: set[str] = set()
    lines = [f"**我的待办与待审批汇总** · {p.user.name} · 截至 {today()}"]

    work_data = None
    if p.has_menu("portal"):
        try:
            work_data, mode = _read_full(tools, p, "portal.personal_work")
            modes.add(mode)
        except BizError:
            work_data = None

    approvals_data = None
    try:
        approvals_data, mode = _read_full(tools, p, "notify.my_approvals")
        modes.add(mode)
    except BizError:
        approvals_data = None

    notif_data = None
    try:
        notif_data, mode = _read_full(tools, p, "notify.my_notifications", {"query": {"unread": True, "page_size": 10}})
        modes.add(mode)
    except BizError:
        notif_data = None

    work_stats = (work_data or {}).get("stats") or {}
    todos = (work_data or {}).get("todos") or []
    approval_items = (approvals_data or {}).get("items") or []
    pending_approvals = [a for a in approval_items if a.get("status") == "审批中"]
    rejected_approvals = [a for a in approval_items if a.get("status") == "已驳回"]
    failed_dispatch = [a for a in approval_items if a.get("register") == "登记失败待人工"]
    unread_count = int((notif_data or {}).get("unread") or 0)

    summary_parts = []
    if p.has_menu("operations") and work_data is not None:
        summary_parts.append(
            f"运营待办 **{work_stats.get('todos', len(todos))} 项**"
            f"（逾期 {work_stats.get('overdue', 0)}、待反馈 {work_stats.get('needs_feedback', 0)}、"
            f"待审核 {work_stats.get('reviews', 0)}、待回复 {work_stats.get('replies', 0)}）"
        )
    summary_parts.append(
        f"我的审批中 **{len(pending_approvals)} 单**"
        + (f"（已驳回 {len(rejected_approvals)} 单）" if rejected_approvals else "")
        + (f"（登记待人工 {len(failed_dispatch)} 单）" if failed_dispatch else "")
    )
    summary_parts.append(f"未读通知 **{unread_count} 条**")
    lines.append("当前共有：" + "；".join(summary_parts) + "。")

    if todos:
        ranked = sorted(todos, key=lambda r: (not bool(r.get("overdue")), str(r.get("due_date") or "9999-12-31")))
        table = ["| 运营待办任务 | 所属项目 | 截止日期 | 状态 |", "| --- | --- | --- | --- |"]
        for row in ranked[:8]:
            flags = []
            if row.get("overdue"):
                flags.append("逾期")
            if row.get("can_review") or row.get("can_review_delay"):
                flags.append("待审核")
            if row.get("needs_update"):
                flags.append("待反馈")
            if row.get("pending_replies"):
                flags.append("待回复")
            if not flags:
                flags.append("进行中")
            table.append(f"| {_cell(row.get('title'))} | {_cell(row.get('project_name'))} | {row.get('due_date') or '—'} | {'、'.join(flags)} |")
        lines.append("### 运营待办（优先显示逾期与临期）\n\n" + "\n".join(table))
        if len(todos) > 8:
            lines.append(f"共 {len(todos)} 项待办，以上展示前 8 项。")
        _append_link(tools, "查看运营项目待办", "/operations")

    actionable_approvals = pending_approvals + rejected_approvals + [a for a in failed_dispatch if a not in pending_approvals and a not in rejected_approvals]
    if actionable_approvals:
        table = ["| 审批单号 | 类型 | 事项 | 状态 | 登记状态 |", "| --- | --- | --- | --- | --- |"]
        for row in actionable_approvals[:8]:
            table.append(
                f"| {_cell(row.get('sp_no'), 32)} | {_cell(row.get('type'), 24)} | {_cell(row.get('subject') or '—', 48)} | "
                f"{_cell(row.get('status') or '—', 16)} | {_cell(row.get('register') or '—', 20)} |"
            )
        lines.append("### 进行中与需关注的审批\n\n" + "\n".join(table))
    elif approvals_data is not None:
        lines.append("目前没有审批中或被驳回的本人审批单。")

    if unread_count > 0:
        _append_link(tools, "查看未读通知", "/notifications")
    elif not todos and not actionable_approvals:
        lines.append("当前暂无需要立即处理的待办事项或待审批单据。")

    return "\n\n".join(lines) + _mock_note(modes)


# ---------- (b) 车辆管理本月概况与费用快查 ----------
def _vehicle_month_overview(p, tools) -> str:
    if not (p.has_menu("hr") and p.has_section("hr", "vehicles")):
        return "当前账号未开通「人事中心 · 车辆管理」权限，无法查询本月车辆概况与费用。"
    start, end = month_range()
    try:
        data, mode = _read_full(tools, p, "vehicles.dashboard", {"query": {"start": str(start), "end": str(end)}})
    except BizError as exc:
        if exc.http_status == 403:
            return "当前账号无权查看车辆管理统计，请联系管理员核对「车辆管理」分区权限。"
        return f"本月车辆概况暂时无法核实：{exc.message}"

    totals = data.get("totals") or {}
    vehicles = data.get("vehicles") or []
    alerts = data.get("alerts") or []
    by_vehicle = [row for row in (data.get("by_vehicle") or [])
                  if Decimal(str(row.get("expense_total") or 0)) > 0 or int(row.get("use_count") or 0) > 0 or int(row.get("fuel_count") or 0) > 0]
    active_cars = sum(1 for v in vehicles if v.get("active", True))
    scope_label = _SCOPE_LABELS.get(data.get("data_scope"), "当前授权范围")

    lines = [
        f"**车辆管理本月概况与费用** · {data.get('start', start)} 至 {data.get('end', end)} · {scope_label}",
        f"当前可见车辆 **{len(vehicles)} 辆**（在用 {active_cars} 辆），本月累计核实费用 **{_money(totals.get('expense_total'))}**"
        f"（已批审批费用 {_money(totals.get('approved_amount'))}，未关联实录费用 {_money(totals.get('manual_amount'))}；已关联实录不重复计入）。"
        f"另有审批中待核费用 {_money(totals.get('pending_amount'))}。",
    ]

    cost_table = [
        "| 费用 / 统计项目 | 数值 |",
        "| --- | ---: |",
        f"| 本月费用合计（expense_total） | {_money(totals.get('expense_total'))} |",
        f"| 加油费用（{int(totals.get('fuel_count') or 0)} 次 / {Decimal(str(totals.get('fuel_liters') or 0)):,.2f} 升） | {_money(totals.get('fuel_amount'))} |",
        f"| 保养费用 | {_money(totals.get('service_amount'))} |",
        f"| 维修费用 | {_money(totals.get('repair_amount'))} |",
        f"| 其他费用 | {_money(totals.get('other_amount'))} |",
        f"| 用车审批（已通过 / 总申请） | {int(totals.get('approved_uses') or 0)} / {int(totals.get('use_count') or 0)} 次 |",
    ]
    lines.append("\n".join(cost_table))

    if by_vehicle:
        ranked = sorted(by_vehicle, key=lambda r: (-Decimal(str(r.get("expense_total") or 0)), -int(r.get("use_count") or 0)))
        v_table = ["| 车牌 | 费用合计 | 加油费 | 保养/维修 | 用车次数 |", "| --- | ---: | ---: | ---: | ---: |"]
        for row in ranked[:10]:
            maint = Decimal(str(row.get("service_amount") or 0)) + Decimal(str(row.get("repair_amount") or 0))
            v_table.append(
                f"| {_cell(row.get('plate'), 24)} | {_money(row.get('expense_total'))} | {_money(row.get('fuel_amount'))} | "
                f"{_money(maint)} | {int(row.get('use_count') or 0)} |"
            )
        lines.append("### 车辆明细排行\n\n" + "\n".join(v_table))

    if alerts:
        overdue_n = sum(1 for a in alerts if a.get("state") == "overdue")
        alert_items = [
            f"- **{_cell(a.get('plate'), 20)}** · {_cell(a.get('message'), 120)}"
            for a in alerts[:6]
        ]
        lines.append(f"### 保养、年检与保险提醒（共 {len(alerts)} 项，已超期 {overdue_n} 项）\n\n" + "\n".join(alert_items))
    else:
        lines.append("当前在用车辆暂无超期或临期的保养、年检、保险提醒。")

    lines.append("注：用车审批申请里程不等于车辆实际行驶里程；如存在未匹配车牌的审批（"
                 f"{int(totals.get('unmatched') or 0)} 单），请先在车辆管理页核对归属。")
    _append_link(tools, "查看车辆管理", "/hr?tab=vehicles")
    return "\n\n".join(lines) + _mock_note({mode})


# ---------- (c) 运营重点项目进度/逾期排行快查 ----------
def _operations_overdue_ranking(p, tools) -> str:
    if not p.has_menu("operations"):
        return "当前账号未开通「运营项目」，无法查询运营项目进度与逾期排行。"
    try:
        data, mode = _read_full(tools, p, "operations.list_operations")
    except BizError as exc:
        if exc.http_status == 403:
            return "当前账号无权查看运营项目清单，请联系项目负责人核对权限。"
        return f"运营项目排行暂时无法核实：{exc.message}"

    with SessionLocal() as db:
        visible = {ident: view for ident, view, _ in operations_scope.visible_views(db, p)}
    items = [row for row in (data.get("items") or []) if row.get("id") in visible]
    if not items:
        return "当前账号没有可见的运营项目，无法生成进度与逾期排行。"

    task_visible = [row for row in items if "tasks" in visible[row["id"]]["sections"]]
    if not task_visible:
        return f"当前可见 {len(items)} 个运营项目，但均未向你的账号开放「任务情况」分区，无法统计进度与逾期排行。"

    def rate_of(row) -> float:
        st = row.get("stats") or {}
        total = int(st.get("total") or 0)
        done = int(st.get("done") or 0)
        return (done / total) if total > 0 else 1.0

    ranked = sorted(
        task_visible,
        key=lambda r: (
            -(int((r.get("stats") or {}).get("overdue") or 0)),
            -(int((r.get("stats") or {}).get("blocked") or 0)),
            -(int((r.get("stats") or {}).get("pending") or 0)),
            rate_of(r),
            str(r.get("name") or ""),
        ),
    )

    stats = data.get("stats") or {}
    overdue_projects = sum(1 for r in ranked if int((r.get("stats") or {}).get("overdue") or 0) > 0)
    lines = [
        f"**运营项目进度与逾期排行** · 截至 {data.get('today', today())} · 可查任务项目 {len(ranked)} 个",
        f"进行中项目累计生效任务 **{int(stats.get('total') or 0)} 项**，已完成 {int(stats.get('done') or 0)} 项，"
        f"未完成 {int(stats.get('pending') or 0)} 项，**逾期 {int(stats.get('overdue') or 0)} 项**（涉及 {overdue_projects} 个项目），"
        f"受阻 {int(stats.get('blocked') or 0)} 项。",
    ]

    table = [
        "| 排名 | 运营项目 | 负责人 | 状态 | 已完成/生效 | 完成率 | 逾期 | 受阻 | 待反馈 |",
        "| ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for idx, row in enumerate(ranked[:15], 1):
        st = row.get("stats") or {}
        total = int(st.get("total") or 0)
        done = int(st.get("done") or 0)
        pct = f"{done / total:.1%}" if total > 0 else "—"
        table.append(
            f"| {idx} | {_cell(row.get('name'), 48)} | {_cell(row.get('owner_name'), 20)} | "
            f"{_STATUS_LABELS.get(row.get('status'), str(row.get('status') or '—'))} | "
            f"{done} / {total} | {pct} | {int(st.get('overdue') or 0)} | "
            f"{int(st.get('blocked') or 0)} | {int(st.get('needs_update') or 0)} |"
        )
    lines.append("\n".join(table))

    overdue_todos = [r for r in (data.get("todos") or []) if r.get("overdue") and r.get("status") != "done"]
    if overdue_todos:
        top_risks = [
            f"- **{_cell(r.get('project_name'), 36)}** / {_cell(r.get('title'), 60)}（{_cell(r.get('owner_name'), 20)}，截止 {r.get('due_date') or '—'}）"
            for r in overdue_todos[:5]
        ]
        lines.append("### 重点逾期任务提醒\n\n" + "\n".join(top_risks))

    lines.append("排序规则：按当前逾期数降序、受阻数降序、未完成数降序与完成率升序排列；待审核与已退回记录未计入生效任务。")
    _append_link(tools, "查看运营项目", "/operations")
    return "\n\n".join(lines) + _mock_note({mode})


# ---------- (d1) 今日/本月考勤异常快查 ----------
def _attendance_exceptions_overview(p, tools, when: str | None) -> str:
    if not (p.has_menu("hr") and p.has_section("hr", "attendance")):
        return "当前账号未开通「人事中心 · 考勤」权限，无法查询考勤异常概览。"

    t = today()
    this_month = f"{t:%Y-%m}"
    if when in ("上月", "上个月"):
        period = prev_month(this_month)
        only_today = False
    elif when in ("今天", "今日"):
        period = this_month
        only_today = True
    else:
        period = this_month
        only_today = False

    modes: set[str] = set()
    scope_label = _SCOPE_LABELS.get(p.data_scope, "当前授权范围")
    try:
        summary_data, mode = _read_full(tools, p, "hr.summary", {"query": {"period": period}})
        modes.add(mode)
    except BizError as exc:
        if exc.http_status == 404:
            # 未导入当月考勤时，顺带查询最近已导入月份给出透明提示，绝不把未导入误报为零异常。
            latest_hint = ""
            try:
                periods_data, p_mode = _read_full(tools, p, "hr.periods")
                modes.add(p_mode)
                if isinstance(periods_data, list) and periods_data:
                    latest_hint = f" 当前最近已导入的考勤月份为 **{periods_data[0].get('period')}**。"
            except BizError:
                pass
            _append_link(tools, "查看考勤核对", "/hr?tab=attendance")
            return f"**{period} 考勤异常概览** · {scope_label}\n\n{period} 尚未导入或当前可见范围内没有该月考勤数据，无法得出异常统计（未按零异常计算）。{latest_hint}" + _mock_note(modes)
        if exc.http_status == 403:
            return "当前账号无权查看该范围的考勤异常，请核对人事考勤分区权限。"
        return f"考勤异常暂时无法核实：{exc.message}"

    excs = summary_data.get("exceptions") or []
    rows = summary_data.get("summary_rows") or []
    totals = summary_data.get("totals") or {}

    if only_today:
        day_str = str(t)
        day_excs = [r for r in excs if str(r.get("work_date") or "") == day_str]
        lines = [f"**今日（{day_str}）考勤异常概览** · {scope_label}"]
        if not day_excs:
            lines.append(
                f"在已导入的 {period} 考勤记录中，今日（{day_str}）暂无迟到、早退、缺卡或旷工记录"
                f"（本月累计迟到 {int(totals.get('late_times') or 0)} 次、早退 {int(totals.get('early_times') or 0)} 次、"
                f"缺卡 {int(totals.get('missing_times') or 0)} 次、旷工 {int(totals.get('absent_times') or 0)} 次）。"
            )
        else:
            type_counts = Counter(tag for r in day_excs for tag in (r.get("types") or []) if tag not in ("请假", "加班"))
            brief = "、".join(f"{k} {v} 次" for k, v in type_counts.items())
            lines.append(f"今日共发现 **{len(day_excs)} 条** 考勤异常（{brief}）。")
            table = ["| 姓名 | 部门 | 异常类型 | 上班打卡 | 下班打卡 |", "| --- | --- | --- | --- | --- |"]
            for r in day_excs[:10]:
                tags = "、".join(t for t in (r.get("types") or []) if t not in ("请假", "加班"))
                table.append(
                    f"| {_cell(r.get('name'), 20)} | {_cell(r.get('dept_name') or '—', 24)} | "
                    f"{_cell(tags, 32)} | {r.get('check_in') or '未打卡'} | {r.get('check_out') or '未打卡'} |"
                )
            lines.append("\n".join(table))
        _append_link(tools, "查看考勤核对", "/hr?tab=attendance")
        return "\n\n".join(lines) + _mock_note(modes)

    total_abnormal = (
        int(totals.get("late_times") or 0)
        + int(totals.get("early_times") or 0)
        + int(totals.get("missing_times") or 0)
        + int(totals.get("absent_times") or 0)
    )
    affected_people = sum(1 for r in rows if int(r.get("abnormal") or 0) > 0)
    lines = [
        f"**{period} 考勤异常概览** · {scope_label}",
        f"共核对 **{len(rows)} 人**，其中 **{affected_people} 人** 存在异常，合计 **{total_abnormal} 次**"
        f"（迟到 {int(totals.get('late_times') or 0)}、早退 {int(totals.get('early_times') or 0)}、"
        f"缺卡 {int(totals.get('missing_times') or 0)}、旷工 {int(totals.get('absent_times') or 0)}）；"
        f"另有请假 {totals.get('leave_days', 0)} 天、加班 {totals.get('overtime_hours', 0)} 小时。",
    ]

    top_rows = [r for r in sorted(rows, key=lambda item: (-int(item.get("abnormal") or 0), str(item.get("name") or ""))) if int(r.get("abnormal") or 0) > 0]
    if top_rows:
        table = ["| 姓名 | 部门 | 异常合计 | 迟到 | 早退 | 缺卡 | 旷工 |", "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
        for r in top_rows[:10]:
            table.append(
                f"| {_cell(r.get('name'), 20)} | {_cell(r.get('dept_name') or '—', 24)} | "
                f"{int(r.get('abnormal') or 0)} | {int(r.get('late_times') or 0)} | {int(r.get('early_times') or 0)} | "
                f"{int(r.get('missing_times') or 0)} | {int(r.get('absent_times') or 0)} |"
            )
        lines.append("\n".join(table))
        if len(top_rows) > 10:
            lines.append(f"异常人员共 {len(top_rows)} 人，以上展示前 10 人。")
    else:
        lines.append("本期已核对范围内暂无迟到、早退、缺卡或旷工异常。")

    cross = summary_data.get("crosscheck") or []
    if cross:
        lines.append(f"跨表核对另发现 **{len(cross)} 项** 待核实事项（如：{_cell(cross[0].get('message'), 80)}）。")

    _append_link(tools, "查看考勤核对", "/hr?tab=attendance")
    return "\n\n".join(lines) + _mock_note(modes)


# ---------- (d2) 海康视频巡检告警概览快查 ----------
def _patrol_alerts_overview(p, tools) -> str:
    if not p.has_section("technical_orders", "hikvision"):
        return "当前账号未开通「技术部工单 / 海康视频巡检」权限，无法查询巡检告警概览。"
    try:
        data, mode = _read_full(tools, p, "hikvision_monitor.dashboard")
    except BizError as exc:
        if exc.http_status == 403:
            return "当前账号无权查看海康视频巡检告警（仅项目参与人和技术部工单管理人员可查看）。"
        return f"海康视频巡检告警暂时无法核实：{exc.message}"

    feeds = data.get("feeds") or {}
    regions = data.get("regions") or []
    school_scope = data.get("school_scope")
    pending = int(data.get("pending") or 0)
    history_count = int(data.get("history_count") or 0)

    def fmt_time(raw) -> str:
        if not raw:
            return "—"
        try:
            return datetime.fromisoformat(str(raw)).astimezone(TZ).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return str(raw)[:16]

    lines = [f"**海康视频巡检告警概览** · 截至 {today()}"]
    if not school_scope:
        lines.append("当前尚未同步学校安装台账范围，暂无法核对点位离线告警。")
        _append_link(tools, "查看海康视频巡检", "/technical-orders/hikvision")
        return "\n\n".join(lines) + _mock_note({mode})

    cam = feeds.get("camera") or {}
    enc = feeds.get("encoder") or {}
    unrec = feeds.get("unrecorded") or {}
    lines.append(
        f"当前纳入巡检学校范围共 **{school_scope.get('installed', 0)} 所**（来源：{_cell(school_scope.get('file_name'), 40)}）。"
        f"待核实离线事件 **{pending} 条**，历史累计记录 **{history_count} 条**。"
    )

    feed_table = [
        "| 巡检项 | 采集状态 | 总数 | 当前异常/离线 | 最近成功时间 |",
        "| --- | --- | ---: | ---: | --- |",
    ]
    for key, label in (("camera", "监控点"), ("encoder", "编码设备"), ("unrecorded", "在线未录制")):
        f = feeds.get(key) or {}
        state_text = _FEED_STATE_LABELS.get(f.get("state"), str(f.get("state") or "—"))
        total_str = str(f["total"]) if f.get("total") is not None else "—"
        off_str = str(f["offline"]) if f.get("offline") is not None else "—"
        feed_table.append(f"| {label} | {state_text} | {total_str} | {off_str} | {fmt_time(f.get('last_success'))} |")
    lines.append("\n".join(feed_table))

    if regions:
        reg_table = [
            "| 区域 / 学校 | 监控点离线 | 编码设备离线 | 在线未录制 | 异常合计 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for reg in regions[:8]:
            c_n = int(reg.get("camera") or 0)
            e_n = int(reg.get("encoder") or 0)
            u_n = int(reg.get("unrecorded") or 0)
            reg_table.append(f"| {_cell(reg.get('name'), 40)} | {c_n} | {e_n} | {u_n} | {c_n + e_n + u_n} |")
        lines.append("### 异常区域排行（前 8）\n\n" + "\n".join(reg_table))
    elif any(f.get("state") in ("waiting", "failed") for f in (cam, enc, unrec)):
        lines.append("部分采集源尚在等待上报或采集失败，当前无可核实的区域离线分布（未按零告警计算）。")
    else:
        lines.append("当前范围内各区域暂无实时离线或在线未录制告警。")

    _append_link(tools, "查看海康视频巡检", "/technical-orders/hikvision")
    return "\n\n".join(lines) + _mock_note({mode})


def answer(message: str, history, principal, account, tools):
    """匹配 4 类高频只读快路径；意图不明确或含写入/复杂条件时返回 None 交由正常 Pi Agent 处理。"""
    raw = (message or "").strip()
    if not raw or len(raw) > 160:
        return None
    if _COMPLEX_OR_WRITE_RE.search(raw) or _PLATE_RE.search(raw):
        return None
    cleaned = _clean(raw)
    if not cleaned:
        return None

    if _TODO_APPROVAL_RE.fullmatch(cleaned):
        return _todo_and_approvals(principal, tools)
    if _VEHICLE_MONTH_RE.fullmatch(cleaned):
        return _vehicle_month_overview(principal, tools)
    if _OPS_RANKING_RE.fullmatch(cleaned):
        return _operations_overdue_ranking(principal, tools)
    if match := _ATTENDANCE_EXC_RE.fullmatch(cleaned):
        return _attendance_exceptions_overview(principal, tools, match.group("when"))
    if _PATROL_ALERT_RE.fullmatch(cleaned):
        return _patrol_alerts_overview(principal, tools)
    return None
