"""RBAC 定义（部门 × 角色）。菜单键与前端 src/config/menu.js 一一对应。

data_scope：self 本人 / dept 本部门 / all 全公司。
portal：门户卡片方案键，见 sys_dict(portal_cards)。
"""

SYSTEM_MANAGEMENT_ROLE = "SYS-MGMT"
STARTER_ROLE = "WB-STARTER"
STARTER_MENUS = ("imports", "mcp")
RECORD_DELETE_BUTTON = "record:delete"
OPERATIONS_FEEDBACK = "operations:feedback"
COLLECTION_RECEIPT_REVIEW = "collections:receipt_review"
COLLECTION_PROJECT_EDIT = "collections:edit_project"
PERFORMANCE_PROJECT_EDIT = "contracts:edit_project"
INDEPENDENT_MODULES = frozenset(("collections", "approvals"))
PROJECT_PAGE_MENUS = ("projects", "general_projects", "history_projects", "tender_projects")
PROJECT_MENUS = {"operations", "market", *PROJECT_PAGE_MENUS}
PROJECT_PRIVILEGED_ACCOUNTS = {"SZGLY", "ken", "ZhuDanDan", "FengSiHao"}
TECHNICAL_DEPARTMENT = "技术服务部"

MENUS = {
    "portal": "工作台", "board": "经营看板", "reports": "报表中心",
    "contracts": "经营业绩", "collections": "回款情况", "approvals": "审批台账", "opportunities": "商机信息", "performance": "业绩与运营",
    "expenses": "报销归集", "flows": "流水核对", "journal": "出纳日记账", "finance_data": "财务数据",
    "profit": "项目利润", "receivables": "开票回款", "submissions": "汇报提交", "projects": "项目台账", "market": "重点项目",
    "general_projects": "一般项目", "history_projects": "历史项目", "tender_projects": "招标与在建",
    "operations": "运营项目", "intel": "竞品情报", "reviews": "项目复盘", "hr": "人事中心", "service": "客服工单",
    "technical_orders": "技术部工单", "competitor_projects": "对手信息",
    "tender": "标书助手", "kb": "知识库", "imports": "资料导入", "clean": "数据清洗", "mcp": "WorkBuddy 接入",
    "operation_records": "操作记录", "admin": "系统管理",
}

# Known business actions, also used by the per-person authorization form.
BUTTONS = {
    "record:manage": "在已授权的业务记录中提出跟进要求",
    RECORD_DELETE_BUTTON: "删除已获准查看的业务记录",
    "operations:manage": "新建及管理参与的运营项目", "operations:view_all": "旧版运营项目范围设置",
    OPERATIONS_FEEDBACK: "反馈运营任务", "operations:archive": "作废与恢复运营任务", "operations:approve": "审核运营任务",
    "project:key": "管理重点项目", "project:weekly": "导出项目周进度", "milestone:write": "维护项目节点",
    "feedback:write": "登记项目进展", "review:write": "编辑项目复盘", "intel:write": "维护竞品情报",
    "contracts:write": "编辑合同", "contracts:export": "导出合同", "contracts:archive": "归档合同",
    "collections:request": "催办回款", COLLECTION_RECEIPT_REVIEW: "回款核对管理",
    COLLECTION_PROJECT_EDIT: "修改回款项目数据",
    PERFORMANCE_PROJECT_EDIT: "修改经营业绩项目数据",
    "receivables:invoice": "登记开票", "receivables:receipt": "登记到账",
    "receivables:correct": "更正开票与到账", "receivables:source": "核对开票与到账来源",
    "expense:allocate": "归集项目报销", "flows:import": "导入银行流水", "flows:match": "核对银行流水",
    "journal:write": "登记出纳日记账", "finance:sync": "同步财务数据", "tax:upload": "上传税务资料",
    "cost:write": "登记项目成本", "report:generate": "生成报表", "board:target": "设置经营目标",
    "profit:all_statements": "全部项目经营报表",
    "profit:operations_read": "仅扩展运营项目报表查看范围",
    "opp:write": "维护商机", "submissions:remind": "催交汇报", "clean:import": "导入清洗数据",
    "imports:handle": "处理待整理资料", "tender:write": "编辑标书资料", "kb:manage": "管理知识库",
    "hr:write": "维护人事资料", "hr:attendance": "维护考勤", "ticket:write": "处理客服工单",
    "technical_orders:team": "查看全部项目工单和售后汇总",
    "technical_orders:department": "查看技术服务部工单和售后汇总",
    "competitor_projects:write": "添加和编辑对手信息",
    "competitor_projects:feedback": "追加对手动态和留言",
    "competitor_projects:delete": "删除对手信息和动态",
}

# 全员可见
PUBLIC_MENUS = ["portal", "kb", "imports", "mcp", "operations"]  # 运营项目数据另按项目成员隔离

FINANCE_MENUS = ["expenses", "flows", "journal", "finance_data", "profit", "reports"]
LEDGER_MENUS = ["contracts", "opportunities", "performance"]

ROLE_DEFS: dict[str, dict] = {
    "ZB-01": {"name": "董事长/总经理", "dept": "ZB", "portal": "exec", "data_scope": "all",
              "menus": ["board", "reports", "receivables", *LEDGER_MENUS, *FINANCE_MENUS, "submissions", *PROJECT_PAGE_MENUS, "market",
                        "intel", "competitor_projects", "reviews", "hr", "service", "tender"],
              "buttons": ["board:target", "contracts:export", "report:generate", "operations:manage", "operations:approve", "collections:request"]},
    "ZB-02": {"name": "总经办专员", "dept": "ZB", "portal": "exec_staff", "data_scope": "all",
              "menus": ["board", "reports", "contracts", "opportunities", "performance", "submissions", *PROJECT_PAGE_MENUS, "market"],
              "buttons": ["board:target", "submissions:remind", "report:generate", "contracts:export"]},
    "CW-01": {"name": "财务经理", "dept": "CW", "portal": "finance", "data_scope": "all",
              "menus": [*FINANCE_MENUS, "contracts", "board", "receivables"],
              "buttons": ["expense:allocate", "flows:import", "flows:match", "journal:write", "finance:sync",
                          "tax:upload", "cost:write", "report:generate", "contracts:archive", "contracts:export",
                          "receivables:invoice", "receivables:receipt", "receivables:correct", "receivables:source"]},
    "CW-02": {"name": "出纳", "dept": "CW", "portal": "cashier", "data_scope": "all",
              "menus": ["flows", "journal", "expenses", "reports", "receivables"],
              "buttons": ["flows:import", "flows:match", "journal:write", "receivables:receipt"]},
    "CW-03": {"name": "会计", "dept": "CW", "portal": "finance", "data_scope": "all",
              "menus": [*FINANCE_MENUS, "contracts", "receivables"],
              "buttons": ["expense:allocate", "finance:sync", "tax:upload", "cost:write", "report:generate", "receivables:invoice"]},
    "SC-01": {"name": "市场经理", "dept": "SC", "portal": "market", "data_scope": "all",
              "menus": ["market", *PROJECT_PAGE_MENUS, "intel", "competitor_projects", "reviews", "reports", "contracts", "opportunities", "submissions"],
              "buttons": ["intel:write", "competitor_projects:write", "competitor_projects:feedback",
                          "review:write", "feedback:write", "report:generate", "project:key", "operations:manage", "collections:request"]},
    "SC-02": {"name": "市场专员", "dept": "SC", "portal": "market", "data_scope": "all",
              "menus": ["market", *PROJECT_PAGE_MENUS, "intel", "competitor_projects", "reviews", "reports", "opportunities"],
              "buttons": ["intel:write", "competitor_projects:write", "competitor_projects:feedback",
                          "feedback:write", "review:write"]},
    "YX-01": {"name": "营销管控专员", "dept": "YX", "portal": "marketing", "data_scope": "all",
              "menus": [*LEDGER_MENUS, "clean", "reports", *PROJECT_PAGE_MENUS],
              "buttons": ["contracts:write", "contracts:export", "contracts:archive", "opp:write", "clean:import",
                          "imports:handle"]},
    "CP-01": {"name": "售前工程师/方案经理", "dept": "CP", "portal": "product", "data_scope": "dept",
              "menus": ["tender", *PROJECT_PAGE_MENUS], "buttons": ["tender:write"]},
    "RS-01": {"name": "HR", "dept": "RS", "portal": "hr", "data_scope": "all",
              "menus": ["hr", "submissions"], "buttons": ["hr:write", "hr:attendance", "submissions:remind"]},
    "XM-01": {"name": "项目经理", "dept": "XM", "portal": "pm", "data_scope": "self",
              "menus": [*PROJECT_PAGE_MENUS], "buttons": ["milestone:write", "feedback:write", "project:weekly"]},
    "XM-02": {"name": "项目工程师", "dept": "XM", "portal": "pm", "data_scope": "self",
              "menus": [*PROJECT_PAGE_MENUS], "buttons": ["feedback:write"]},
    "KF-01": {"name": "客服专员", "dept": "KF", "portal": "service", "data_scope": "dept",
              "menus": ["service"], "buttons": ["ticket:write"]},
    "EMP": {"name": "普通员工", "dept": "*", "portal": "employee", "data_scope": "self", "menus": [], "buttons": []},
    STARTER_ROLE: {"name": "工作台基础使用", "dept": "*", "portal": "employee", "data_scope": "self",
                   "menus": list(STARTER_MENUS), "buttons": []},
    "ADMIN-01": {"name": "平台管理员", "dept": "ADMIN", "portal": "admin", "data_scope": "all",
                 "menus": list(MENUS), "buttons": ["*"]},
    # 知识库管理员（附属于本人原有角色）：分类增删改、文档审核/下架/删除、可见全部文档。
    # 只给 kb:manage，不扩其他菜单，也不扩 data_scope。
    "KB-01": {"name": "知识库管理员", "dept": "*", "portal": "employee", "data_scope": "self",
              "menus": [], "buttons": ["kb:manage"]},
    SYSTEM_MANAGEMENT_ROLE: {"name": "系统管理授权", "dept": "*", "portal": "employee", "data_scope": "self",
                             "menus": ["admin"], "buttons": []},
}

# 单独为基础账号开放小聚，不改变既有角色模板、工作台入口或业务授权。
MENUS["xiaoju"] = "小聚"


def default_independent_modules(menus):
    """Defaults that preserve the entry points available before the menu split."""
    grants = set()
    if "contracts" in menus or "receivables" in menus:
        grants.add("collections")
    if "contracts" in menus:
        grants.add("approvals")
    return grants


for code, role in ROLE_DEFS.items():
    role["menus"].extend(sorted(default_independent_modules(role["menus"]) - set(role["menus"])))
    if code != STARTER_ROLE and "*" not in role["buttons"]:
        role["buttons"].append(OPERATIONS_FEEDBACK)


# 首次登录按部门映射默认角色（FR-01-06）
DEPT_DEFAULT_ROLE = {"ZB": "ZB-02", "CW": "CW-03", "SC": "SC-02", "YX": "YX-01", "CP": "CP-01",
                     "RS": "RS-01", "XM": "XM-02", "KF": "KF-01", "ADMIN": "ADMIN-01"}

DEPARTMENTS = [
    ("ZB", "总经办"), ("CW", "财务部"), ("SC", "市场部"), ("YX", "营销管控部"), ("CP", "产品中心"),
    ("RS", "人事部"), ("XM", "项目部"), ("KF", "客服部"), ("ADMIN", "系统管理"),
]

BUSINESS_LINES = {"XY": "数字校园", "AF": "综合智慧安防", "KP": "素质教育考评", "YW": "运维服务", "TD": "待定"}

COMPANY = {
    "name": "广东聚成数智科技有限公司", "short": "聚成数智", "en": "Ju Cheng Technology",
    "intro": "专注智慧教育信息化，聚焦数字校园、综合智慧安防、素质教育考评三大核心业务，提供全流程解决方案。"
             "国家高新技术企业，通过 ISO 质量、环境、职业健康安全三体系认证，AAA 级信用企业；"
             "中国移动政企金牌伙伴、海康威视广东战略合作伙伴，建有广东海洋大学科产教融合实习基地。",
}
