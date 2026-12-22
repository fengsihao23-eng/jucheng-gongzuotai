"""按工单页的统计口径回答月度数量问题，保留相邻追问中的月份。"""
import re
from datetime import datetime, timedelta

from app.core.response import BizError
from app.core.timeutil import TZ, month_range, today
from app.services.technical_orders import can_view_team

_CN_MONTHS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
_MONTH = re.compile(
    r"(?:(20\d{2})年|(去年|今年))?(1[012]|0?[1-9]|十一|十二|[一二三四五六七八九十])月份?"
    r"|(20\d{2})[-/](1[012]|0?[1-9])|上个?月|这个月|本月|当月")
_SCOPE = {"售后": "after_sales", "售后工程师": "after_sales", "项目": "all", "全部项目": "all",
          "技术部": "department", "技术服务部": "department", "技术": "department", "客服": "service", "客服部": "service"}
_CATEGORY = re.compile("|".join(sorted(_SCOPE, key=len, reverse=True)))
_QUERY = re.compile(
    r"(?:请|帮我|给我|麻烦|统计|汇总|查询|看|查|一下|下|我想知道|请问|全公司|公司|的|有|共|一共|总共|多少|几|张|个|单|条|笔|件)*工单"
    r"(?:的|量|数|总数|统计|一共|共|总共|是|有|了|多少|几|张|个|单|条|笔|件|呢|记录)*")
# 限定企微审批/管理后台入口。保留审批状态、指定人员、办理等其他限定词，避免误报总数。
_SYSTEM = re.compile(r"^(?:在)?(?:(?:企业微信|企微)(?:流程审批|审批流程|审批)|(?:公司)?管理后台)(?:里|内|中)?的?")


def _month(match):
    year, relative, month, iso_year, iso_month = match.groups()
    now = today()
    if iso_year:
        return f"{iso_year}-{int(iso_month):02d}"
    if month:
        number = int(month) if month.isdigit() else _CN_MONTHS.index(month) + 1
        return f"{int(year) if year else now.year - int(relative == '去年')}-{number:02d}"
    if match[0].startswith("上"):
        now = now.replace(day=1) - timedelta(days=1)
    return now.strftime("%Y-%m")


def _question(message, history):
    text = re.sub(r"[\s，,。？?！!]", "", message)
    matches = list(_MONTH.finditer(text))
    if len(matches) > 1:
        return None
    request = _MONTH.sub("", text)
    if "项目工单" in request and "审批中的" not in request:
        request = _SYSTEM.sub("", request)
        request = re.sub(r"^项目工单(?:里|内|中)(?=.*项目工单)", "", request)
    # 只接管数量查询，保留明细、非月度区间、办理、指定人员等请求的正常工具流程。
    categories = _CATEGORY.findall(request)
    if len(categories) > 1:
        return None
    scope = _SCOPE[categories[0]] if categories else "both"
    query = _QUERY.fullmatch(_CATEGORY.sub("", request))
    if not query and request.removesuffix("呢") not in _SCOPE:
        return None
    if matches:
        return (scope, _month(matches[0])) if query else None
    # 只沿用连续工单问题的月份，不能把其他业务中的日期或模型示例带进来。
    for turn in reversed(history or []):
        if turn.get("role") != "user":
            continue
        previous = re.sub(r"\s+", "", turn.get("content", ""))
        if "工单" not in previous:
            break
        periods = list(_MONTH.finditer(previous))
        if len(periods) == 1:
            return scope, _month(periods[0])
        if periods:
            return None
    return (scope, today().strftime("%Y-%m")) if query else None


def _count(value):
    return type(value) is int and value >= 0


def _technical(p, executor, month, requested):
    if not p.has_menu("technical_orders"):
        return "当前账号未开通技术部工单，无法核实项目和售后工单数量。"
    team = can_view_team(p)
    department = p.can("technical_orders:department")
    if requested == "after_sales" and not (team or department):
        return "当前账号只能查看本人负责的项目工单，无法核实售后工程师汇总。"
    scope = "all" if requested == "both" else requested
    if not team and department and scope == "all":
        scope = "department"
    receipt = executor.execute("technical_orders.monthly_orders", {"query": {
        "month": month, "scope": scope, "basis": "submitted", "page": 1, "page_size": 1}})
    data = receipt.get("data") or {}
    expected = scope if team or department else "mine"
    totals = data.get("totals") or {}
    submitted = totals.get("order_count")
    if (not receipt.get("ok") or data.get("month") != month or data.get("scope") != expected
            or data.get("basis") != "submitted" or not _count(submitted) or data.get("total") != submitted):
        return "项目工单的月份、范围或合计尚未核实，请在技术部工单页复核。"

    label = {"all": "全部项目工单", "department": "技术服务部工单",
             "mine": "本人负责的项目工单", "after_sales": "售后工程师工单"}[expected]
    origin = "企业微信项目工单审批 · 含审批中及已通过"
    if data.get("source_mode") == "mock":
        origin += "（演示数据）"
    if synced := data.get("last_synced_at"):
        try:
            origin += f" · 最近核对 {datetime.fromisoformat(synced).astimezone(TZ):%Y-%m-%d %H:%M}"
        except (ValueError, TypeError):
            origin += " · 核对时间不明"
    lines = []
    if expected == "department" and requested != "department":
        lines.append("当前账号未获全部项目工单汇总权限，以下仅含技术服务部。")
    sales = data.get("after_sales") or {}
    if expected == "after_sales" and not sales.get("headcount"):
        return f"当前没有可核对的在职售后工程师名单，无法确认售后工单数量。\n\n{origin}"
    if submitted:
        lines.append(f"**{label}**　当月提交 **{submitted} 张**。")
        done = totals.get("submitted_completed_count")
        if _count(done) and done <= submitted:
            lines.append(f"这批工单截至本次核对已完成 {done} 张。")
    else:
        lines.append(f"**{label}**　当前可见记录中未查到当月提交的工单。")
    completed, carry = totals.get("completed_count"), totals.get("carryover_completed_count")
    if _count(completed) and _count(carry) and completed >= carry and (submitted or completed):
        lines.append(f"按完成时间统计，当月完成 {completed} 张，其中 {carry} 张由以前月份转入。")
    if expected == "after_sales":
        lines.append("按技术服务部在职售后工程师负责的项目工单统计。")
    elif expected == "mine":
        lines.append("仅有本人范围，不能作为团队或公司总数。")
    if expected in {"all", "department"} and sales.get("headcount") and _count(sales.get("order_count")) and submitted:
        lines.append(f"当月提交中，售后工程师负责 {sales['order_count']} 张，已计入上述提交量。")
    return "".join(lines) + "\n\n" + origin


def _customer(executor, month):
    first, last = month_range(month)
    receipt = executor.execute("service.tickets", {"query": {
        "start": first.isoformat(), "end": last.isoformat(), "page": 1, "page_size": 1}})
    count = (receipt.get("data") or {}).get("total")
    if not receipt.get("ok") or not _count(count):
        return "客服工单数量暂未核实。"
    label = "客服工单（演示数据）" if receipt.get("data_mode") == "mock" else "客服工单"
    text = f"当月登记 **{count} 张**。" if count else "当前查到当月登记记录 0 张。"
    return f"**{label}**　{text}"


def answer(message, history, p, executor):
    question = _question(message, history)
    if question is None:
        return None
    requested, month = question
    year, number = month.split("-")
    lines = [f"**{year} 年 {int(number)} 月工单统计**"]
    if requested != "service":
        try:
            lines.append(_technical(p, executor, month, requested))
        except BizError as error:
            lines.append(f"项目工单暂时无法核实。{error.message}")
    if requested in {"both", "service"}:
        if not p.has_menu("service"):
            lines.append("当前账号未开通客服工单，无法核实该项数量。")
        else:
            try:
                lines.append(_customer(executor, month))
            except BizError as error:
                lines.append(f"客服工单暂时无法核实。{error.message}")
    if requested == "both" and p.has_menu("technical_orders") and p.has_menu("service"):
        lines.append("项目工单和客服工单来源不同，未跨系统去重，分开统计。")
    return "\n\n".join(lines)
