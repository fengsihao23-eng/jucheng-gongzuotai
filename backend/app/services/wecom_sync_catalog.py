"""Business destinations and the permissions of their normal workbench entries."""
from dataclasses import dataclass

from app.core.config import settings
from app.core.response import forbidden, not_found


@dataclass(frozen=True)
class Module:
    label: str
    group: str
    path: str
    menus: tuple[str, ...]
    keyword: str
    workbook_view: str = ""
    finance_kinds: tuple[str, ...] = ()


MODULES = {
    "portal": Module("工作台", "总览", "/", ("portal",), "通知"),
    "contracts": Module("经营业绩", "经营", "/contracts", ("contracts",), "合同台账", "contracts"),
    "collections": Module("回款情况", "经营", "/collections", ("contracts", "receivables"), "回款明细", "collections"),
    "opportunities": Module("商机信息", "经营", "/opportunities", ("opportunities",), "市场商机", "opportunities"),
    "tender_projects": Module("招标与在建", "经营", "/tender-projects", ("tender_projects",), "招标项目", "tender"),
    "competitor_projects": Module("对手信息", "经营", "/tender-projects", ("competitor_projects",), "竞争对手"),
    "board": Module("经营看板", "经营", "/board", ("board",), "经营汇报", "board"),
    "receivables": Module("开票回款", "财务", "/receivables", ("receivables",), "收款记录明细表",
                          finance_kinds=("invoice", "collection_receipt")),
    "expenses": Module("报销归集", "财务", "/expenses", ("expenses",), "报销"),
    "flows": Module("流水核对", "财务", "/flows", ("flows",), "银行流水"),
    "journal": Module("出纳日记账", "财务", "/journal", ("journal",), "日记帐",
                      finance_kinds=("bank_receipt", "bank_expense", "cash_journal")),
    "profit": Module("项目利润", "财务", "/profit", ("profit",), "项目利润"),
    "finance_data": Module("财务数据", "财务", "/finance-data", ("finance_data",), "财务报表"),
    "operations": Module("运营项目", "市场与项目", "/operations", ("operations",), "运营项目"),
    "market": Module("重点项目", "市场与项目", "/market", ("market",), "重点项目"),
    "general_projects": Module("一般项目", "市场与项目", "/general-projects", ("general_projects",), "一般项目"),
    "projects": Module("项目台账", "市场与项目", "/projects", ("projects",), "项目台账"),
    "history_projects": Module("历史项目", "市场与项目", "/history-projects", ("history_projects",), "项目归档"),
    "intel": Module("竞品情报", "市场与项目", "/intel", ("intel",), "竞品"),
    "reviews": Module("项目复盘", "市场与项目", "/reviews", ("reviews",), "项目复盘"),
    "tender": Module("标书助手", "部门场景", "/tender", ("tender",), "标书"),
    "technical_orders": Module("技术部工单", "部门场景", "/technical-orders", ("technical_orders",), "技术工单"),
    "service": Module("客服工单", "部门场景", "/service", ("service",), "客服工单"),
    "hr": Module("人事中心", "部门场景", "/hr", ("hr",), "人员花名册"),
    "reports": Module("报表中心", "报表与记录", "/reports", ("reports",), "报表"),
    "submissions": Module("汇报提交", "报表与记录", "/submissions", ("submissions",), "工作汇报"),
    "approvals": Module("审批台账", "报表与记录", "/approvals", ("contracts",), "审批编号"),
    "performance": Module("业绩与运营", "报表与记录", "/performance", ("performance",), "业绩", "performance"),
    "clean": Module("数据清洗", "报表与记录", "/clean", ("clean",), "数据登记"),
    "operation_records": Module("操作记录", "报表与记录", "/operation-records", ("operation_records",), "平台管理方案"),
    "kb": Module("知识库", "公共", "/kb", ("kb",), "制度"),
    "imports": Module("资料导入", "公共", "/imports", ("imports",), "资料"),
    "mcp": Module("WorkBuddy 接入", "公共", "/workbuddy", ("mcp",), "接口说明"),
    "admin": Module("系统管理", "公共", "/admin", ("admin",), "平台管理方案"),
}


def can_manage(p):
    return p.is_system_manager and p.user.wecom_userid == settings.wecom_sync_reader_userid


def require_manager(p):
    if not can_manage(p):
        raise forbidden("请使用已绑定机器人的「演示平台管理员」账号配置来源")


def module_for(p, key):
    module = MODULES.get(key)
    if not module:
        raise not_found("工作台模块")
    # 财务、项目及管理员页面继续使用各自原有的菜单授权。
    if not any(p.has_menu(menu) for menu in module.menus):
        raise forbidden("当前账号没有此模块访问权限")
    return module
