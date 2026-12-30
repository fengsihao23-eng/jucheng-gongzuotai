"""可配置的小项及操作归属；管理页面和运行时共用这份目录。"""

from app.core.permissions import COLLECTION_RECEIPT_REVIEW, OPERATIONS_FEEDBACK

OPERATION_SECTIONS = {
    "tasks": "任务情况 / 月度任务 / 当前待办", "team": "项目团队", "competitors": "对手信息",
    "progress": "项目进度", "reports": "周报 / 月报", "outreach": "市场开拓",
    "procurement": "学校采购", "after_sales": "售后处理登记", "income": "收入情况", "products": "设备产品库",
    "funds": "经费与审批", "warehouse": "仓库物料", "device_maintenance": "设备运维",
    "arrears": "欠费维护 / 欠款维护", "collection_maintenance": "回款维护",
    "customers": "客户资料维护", "scrap": "设备报废", "user_list": "用户清单", "settings": "工作设置",
}

HR_SECTIONS = {
    "overview": "概览", "employees": "员工档案", "vehicles": "车辆管理", "attendance": "考勤核对", "alerts": "到期预警",
    "docs": "文书中心", "recruit": "招聘", "analysis": "人力分析", "qa": "员工答疑",
}

MENU_SECTIONS = {"operations": OPERATION_SECTIONS, "hr": HR_SECTIONS}

BUTTON_MENUS = {
    "portal": ["record:manage", "record:delete"],
    "operations": [OPERATIONS_FEEDBACK, "operations:manage", "operations:archive", "operations:approve"],
    "market": ["project:key"],
    "reviews": ["review:write"], "intel": ["intel:write"],
    "contracts": ["contracts:write", "contracts:export", "contracts:archive"],
    "collections": ["collections:request", COLLECTION_RECEIPT_REVIEW],
    "receivables": ["receivables:invoice", "receivables:receipt", "receivables:correct", "receivables:source"],
    "expenses": ["expense:allocate"], "flows": ["flows:import", "flows:match"],
    "journal": ["journal:write"], "finance_data": ["finance:sync", "tax:upload"],
    "profit": ["cost:write"], "reports": ["report:generate"], "board": ["board:target"],
    "opportunities": ["opp:write"], "submissions": ["submissions:remind"], "clean": ["clean:import"],
    "imports": ["imports:handle"], "tender": ["tender:write"], "kb": ["kb:manage"],
    "hr": ["hr:write", "hr:attendance"], "service": ["ticket:write"],
    "technical_orders": ["technical_orders:team", "technical_orders:department"],
    "competitor_projects": ["competitor_projects:write", "competitor_projects:feedback", "competitor_projects:delete"],
}
PROJECT_ACTIONS = ("milestone:write", "feedback:write", "project:weekly")


def permission_groups(menus, buttons):
    assigned = {button for items in BUTTON_MENUS.values() for button in items} | {"operations:view_all", *PROJECT_ACTIONS}
    groups = [{"key": key, "label": label, "sections": MENU_SECTIONS.get(key, {}),
               "buttons": {button: buttons[button] for button in BUTTON_MENUS.get(key, []) if button in buttons}}
              for key, label in menus.items()]
    project = {key: buttons[key] for key in PROJECT_ACTIONS if key in buttons}
    if project:
        groups.append({"key": None, "id": "project-actions", "label": "项目流程操作", "sections": {}, "buttons": project,
                       "hint": "可在已授权的项目流程中执行以下操作。"})
    other = {key: label for key, label in buttons.items() if key not in assigned and key != "*"}
    if other:
        groups.append({"key": None, "id": "other-actions", "label": "其他操作", "sections": {}, "buttons": other})
    return groups
