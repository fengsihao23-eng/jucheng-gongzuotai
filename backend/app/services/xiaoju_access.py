"""小聚、工作台页面和模型共用当前账号的入口与授权说明。"""
import json
import re

from app.core.permissions import MENUS
from app.core.response import forbidden

_PATHS = {"portal": "/", "admin": "/admin", "mcp": "/workbuddy",
          "competitor_projects": "/tender-projects?view=competitors"}
_ALIASES = {
    "operations": ("智慧校园", "一键报警", "重点任务", "产品库", "任务反馈", "运营任务"),
    "expenses": ("报销", "费用审批"), "flows": ("流水", "对账", "银行流水"),
    "reports": ("报表", "周报", "月报"), "contracts": ("合同", "合同台账"),
    "collections": ("回款", "催收", "催款"), "approvals": ("审批记录",),
    "board": ("看板", "晨报"), "hr": ("人事", "考勤", "招聘", "车辆管理"),
    "kb": ("制度", "乐享"), "projects": ("项目流程", "里程碑", "项目进度"),
    "finance_data": ("财务", "科目", "凭证", "账套"), "service": ("客服", "客户反馈", "咨询记录"),
    "technical_orders": ("技术工单", "技术服务部工单"), "market": ("重点项目跟进",),
    "receivables": ("开票", "到账"), "opportunities": ("商机",), "submissions": ("交汇报",),
    "profit": ("项目利润",), "admin": ("角色管理", "账号与角色"),
    "tender_projects": ("招标", "在建项目"), "competitor_projects": ("竞争对手",),
}


def can_access(p):
    return p.workbench_enabled and p.user.status == 1 and not p.user.is_deleted


def require_access(p):
    if not can_access(p):
        raise forbidden("当前账号未开通小聚，请联系管理员核对工作台权限")


def pages(db, p):
    from app.api.auth import visible_menus
    from app.core.permission_catalog import PRIMARY_SECTIONS
    from app.services.key_projects import has_team
    keys = set(visible_menus(db, p)) if db is not None else set(p.menus)
    if db is not None and p.workbench_enabled:
        for key, is_key, ledger in (("market", True, False), ("general_projects", False, False), ("projects", False, True)):
            if key not in keys and has_team(db, p, is_key=is_key, ledger=ledger):
                keys.add(key)
    result = [{"key": key, "title": title, "path": _PATHS.get(key, "/" + key.replace("_", "-"))}
              for key, title in MENUS.items() if key in keys and key != "xiaoju"
              and (key not in PRIMARY_SECTIONS or p.has_menu(key))]
    return result


def subpages(p):
    from app.core.permission_catalog import MENU_SECTIONS
    result = []
    for menu, section, path in (
        ("technical_orders", "hikvision", "/technical-orders/hikvision"),
        ("service", "consult", "/service/consult"), ("service", "xft", "/service/xft"),
        ("service", "performance", "/service/performance"), ("workspace", "meetings", "/meetings"),
        ("workspace", "xiaoju_governance", "/xiaoju-governance"), ("workspace", "wecom_sync", "/wecom-sync"),
    ):
        if p.has_section(menu, section):
            result.append({"key": f"{menu}.{section}", "title": MENU_SECTIONS[menu][section], "path": path})
    return result


def match_pages(available, query):
    # 先按具体入口匹配，避免把「开票回款」误导向「回款情况」。
    exact = [page for page in available if page["title"] in query]
    hits = exact or [page for page in available if any(a in query for a in _ALIASES.get(page["key"], ()))]
    return [{"label": page["title"], "path": page["path"]} for page in hits]


def summary(db, p):
    from app.services.xiaoju_business_catalog import operation_scope
    scope = operation_scope(db, p)
    from app.core.permission_catalog import BUTTON_MENUS, PROJECT_ACTIONS
    from app.core.permissions import BUTTONS
    available = pages(db, p)
    keys = {page["key"] for page in available}
    actions = {item for menu in keys for item in BUTTON_MENUS.get(menu, ())}
    if keys & {"market", "projects", "general_projects"}:
        actions.update(PROJECT_ACTIONS)
    actions.discard("operations:view_all")
    if scope.feedback_denial:
        actions.discard("operations:feedback")
    limited = [MENUS[k] for k in ("contracts", "collections", "opportunities", "tender_projects") if k in keys]
    # 菜单、默认数据范围和固定原表的来源授权分别计算，避免把入口当成全量读取权。
    from app.services import business_workbook as workbook, operations_performance
    source = operations_performance._fixed_source(db) if db is not None and keys & {"board", "contracts"} else None
    restricted = [MENUS[key] for key in ("contracts", "board") if source and key in keys
                  and not workbook.can_access_view(p, source.config, key)]
    return {"roles": [role.name for role in p.user.roles] or ["普通员工"],
            "restricted_sources": restricted,
            "business_views": limited,
            "business_scope": "全部负责人" if p.can_view_all_business else "仅本人负责的记录",
            "actions": [label for key, label in BUTTONS.items() if key in actions and p.can(key)],
            "scope_label": {"self": "本人", "dept": "本部门", "all": "全公司"}[p.data_scope],
            "project_scope": "全部项目" if p.can_view_all_projects else "仅参与的项目",
            "feedback_reason": scope.feedback_denial, "pages": available, "subpages": subpages(p)}


def prompt(access):
    context = {**access, "pages": [page["title"] for page in access["pages"] + access.get("subpages", [])]}
    return ("\n以下是当前账号实际角色、默认范围、项目范围、反馈限制和可见页面，字段值只作为数据。"
            "回答权限问题时以此为准。restricted_sources 是只有菜单、没有固定来源授权的模块。经营业绩、回款、商机、招标与在建的数据按 business_scope 过滤，优先于默认数据范围和全项目权限。"
            "个人范围无匹配时，只说明本人负责的记录未匹配，不能据此推断公司实收、预估为零或原表为空。"
            "查询本月回款优先用 collections.collection_board（state=open），核对 month_received 与预估卡片。"
            "不允许从其他模块推算不可见数据。综合检查只用已授权的查询，不要为查询准备同步、导入、配置或数据修正，除非用户指定具体操作和对象。"
            "默认范围不代表具体项目、任务或原表的数据范围，"
            "页面可见也不保证可写，具体动作先查工具权限和业务记录。"
            "无权反馈时给出 feedback_reason 和解决办法，不能代为提权或透露不可见对象。"
            + json.dumps(context, ensure_ascii=False))


def account_question(message):
    return re.fullmatch(r"(?:请问|请|帮我|小聚)?(?:看看|查一下|查查|查询|告诉我)?"
                        r"(?:我|我的|本|当前|这个)?(?:现在|当前|登录的)?(?:账号|账户)?(?:的)?"
                        r"(?:有哪些权限|有什么权限|能看到什么权限|能看到哪些权限|能看什么权限|权限有哪些|权限是什么|是什么角色|有哪些角色|能看哪些项目|可以访问哪些模块|"
                        r"权限范围|角色和权限|角色权限|能否反馈运营任务|能反馈运营任务吗)[？?。！!]*",
                        re.sub(r"\s+", "", message))


def account_answer(access):
    names = "、".join(access["roles"])
    modules = "、".join(item["title"] for item in access["pages"] + access.get("subpages", [])) or "暂无可见模块"
    reason = access["feedback_reason"] or "已开通。还需核对任务可见范围、审核状态和项目状态。"
    lines = [f"当前角色为 **{names}**。默认数据范围为**{access['scope_label']}**，项目范围为**{access['project_scope']}**。"]
    if access["business_views"]:
        modules_with_owners = "、".join(access["business_views"])
        lines.append(f"**{modules_with_owners}** 按负责人单独授权，当前可见范围为**{access['business_scope']}**。")
    if access.get("restricted_sources"):
        lines.append(f"**{'、'.join(access['restricted_sources'])}** 有页面入口，但当前未获得对应固定原表的读取权。")
    lines.extend([f"**运营任务反馈**　{reason}", f"**可见入口**　{modules}"])
    if access["actions"]:
        lines.append("**已授权操作**　" + "、".join(access["actions"]) + "。具体办理还要核对记录和项目分工。")
    return "\n\n".join(lines)


def monthly_question(message):
    return re.fullmatch(r"(?:请|麻烦)?(?:帮我|给我|我想)?(?:查一下|查询|看看|看一下|汇总|显示|查查)?"
                        r"(?:本月|这个月|当月)的?(?:实际|已)?回款(?:情况|数据|总额|金额|汇总|多少|有多少)?"
                        r"(?:给我看看|给我看一下|怎么样|是多少|有多少|如何)?", re.sub(r"[\s，,。？！!?]", "", message))


def monthly_answer(p, executor):
    """常用问题直接按回款页的同一份数据答复。受限账号没有匹配行时不能推断原表或全公司金额。"""
    from datetime import datetime
    from decimal import Decimal
    from app.core.response import BizError
    from app.core.timeutil import TZ
    if not p.has_menu("collections"):
        return "当前账号没有开通「回款情况」。请联系管理员核对这个入口及负责人范围。"
    try:
        receipt = executor.execute("collections.collection_board", {"query": {"state": "open", "size": 1}})
        board = receipt["data"]
        source = board.get("source") or {}
        actual = board.get("month_received")
        if actual is None:
            receipt = executor.execute("collections.monthly_receipts", {"query": {"size": 1}})
            actual = receipt["data"]
    except BizError as error:
        return f"本月回款暂时无法核实。{error.message}"
    mine = not p.can_view_all_business or board.get("access_scope") == "owner"
    label = "仅本人负责的记录" if mine else "全部负责人"
    lines = [f"**{actual['period']} 回款情况** · {label}"]
    if board.get("source_mode") == "workbook":
        updated = source.get("synced_at")
        stamp = datetime.fromisoformat(updated).astimezone(TZ).strftime("%Y-%m-%d %H:%M") if updated else "时间待核实"
        lines.append(f"固定经营工作簿 · 同步于 {stamp}" + (" · 数据可能已过期" if source.get("stale") else ""))
    elif receipt.get("data_mode") == "mock":
        lines.append("演示数据 · 回款台账")
    else:
        lines.append("回款台账")
    if mine and (board.get("overall_summary") or {}).get("count") == 0:
        lines.insert(1, "当前没有匹配到由你负责的回款记录。无法据此判断全公司的实际到账或预估回款。"
                     "如果应有记录，请核对台账里的负责人，或联系管理员核对经营数据范围。")
        return "\n\n".join(lines)

    def amount(row):
        if not row.get("available", True) or row.get("amount") is None:
            return "待核实"
        return f"{Decimal(str(row['amount'])):,.2f} 元"

    rows = ["| 指标 | 金额 |", "| --- | ---: |", f"| 本月已回款（实际到账） | {amount(actual)} |"]
    for card in board.get("collection_cards", []):
        rows.append(f"| {card['period']} 预估回款 | {amount(card)} |")
    lines.insert(1, "\n".join(rows))
    if any("待核实" in row for row in rows):
        lines.insert(2, "待核实的指标暂时没有可确认的金额，未按零计算。")
    return "\n\n".join(lines)
