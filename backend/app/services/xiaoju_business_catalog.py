"""从现有业务路由生成小聚能力目录，沿用菜单、按钮与服务内的数据权限。"""
import ast
import hashlib
import inspect
import textwrap
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from pydantic import create_model
from sqlalchemy import select

from app.core.deps import Principal
from app.core.response import forbidden, not_found
from app.models import McpTool

MODULES = {
    "operations": ("运营项目与重点任务", "/operations"),
    "auth": ("我的账号与工作台", "/account"),
    "portal": ("个人工作台", "/"), "board": ("经营看板", "/board"),
    "contracts": ("合同与回款", "/contracts"), "submissions": ("汇报与催交", "/submissions"),
    "business_workbook": ("固定表格经营数据（五块页面的唯一来源）", "/contracts"),
    "expenses": ("报销归集", "/expenses"), "flows": ("银行流水核对", "/flows"),
    "journal": ("出纳日记账", "/journal"), "finance_data": ("财务数据与税务", "/finance-data"),
    "reports": ("报表与项目利润", "/reports"), "projects": ("项目与进度", "/projects"),
    "receivables": ("开票与收款", "/receivables"),
    "collections": ("经营回款与跟进", "/collections"),
    "market": ("重点项目、市场情报与复盘", "/market"), "opportunities": ("商机管理", "/opportunities"),
    "competitor_projects": ("竞争对手项目台账", "/tender-projects?view=competitors"),
    "performance": ("业绩与运营", "/performance"), "clean": ("数据清洗导入", "/clean"),
    "hr": ("人事考勤与招聘", "/hr"), "service": ("客服工单", "/service"),
    "cs_workbench": ("客服咨询与绩效", "/service/consult"),
    "technical_orders": ("技术部工单", "/technical-orders"),
    "tender": ("标书与方案", "/tender"), "kb": ("知识库", "/kb"),
    "admin": ("系统管理", "/admin"), "notify": ("我的通知", "/notifications"),
    "mcp_config": ("公司工具接入", "/workbuddy"),
    "wecom_cli": ("企业微信个人连接", "/workbuddy"),
    "wecom_personal": ("企业微信待办与日程", "/account"),
    "wecom_approval": ("企业微信审批", "/expenses"),
    "wecom_external": ("企业微信客户联系", "/opportunities"),
    "wecom_console": ("企业微信接口中心", "/admin/wecom-api"),
    "wecom_sync": ("企业微信模块同步", "/wecom-sync"),
    "imports": ("资料导入与处理进度", "/imports"),
    "record_followups": ("业务留言与进展跟进", "/notifications"),
}

# Identity, credentials and sign-off stay in their dedicated UI. The rest of the
# registered business routes are covered automatically, using their actual guards.
ROUTE_EXCLUSIONS = {
    # Evidence and administrator audit exports stay in the dedicated, read-only UI.
    "operation_records.ui_event", "operation_records.options", "operation_records.export",
    "operation_records.listing", "operation_records.detail",
    "business_workbook.request_collection_followup", "business_workbook.reply_collection_followup",
    "business_workbook.cancel_collection_followup", "business_workbook.export_opportunities",
    "business_workbook.update_collection_progress", "business_workbook.submit_collection_execution",
    "business_workbook.draft_collection_execution", "business_workbook.save_collection_report",
    "auth.login_config", "auth.login", "auth.wecom_authorize_url", "auth.wecom_oauth",
    "auth.logout", "auth.change_password", "auth.reset_mcp_token", "auth.verify_identity",
    "mcp_config.client_config", "mcp_config.self_test", "mcp_config.config_with_token",
    "wecom_personal.bind_start", "wecom_personal.bind_status", "wecom_personal.bind_qr", "wecom_personal.bind_cancel",
    "wecom_console.put_credential",
    # Recent-login operations and reviewed external-source workflows stay in their own UI.
    "admin.set_roles", "admin.set_status", "admin.update_role", "admin.set_personal_permissions",
    "admin.deletion_password", "admin.save_deletion_password",
    "admin.delete_user", "admin.delete_dict", "record_deletions.remove_record",
    "contracts.delete_sync_source", "finance_data.cost_delete", "imports.withdraw", "journal.delete",
    "kb.delete_category", "kb.delete_doc", "market.delete_intel", "market.delete_key_project",
    "operations.delete_operation", "operations.remove_operation_member", "operations.delete_school",
    "projects.del_ms", "receivables.void", "tender.delete_doc",
    "operations.delete_task", "operations.archive_operation_task", "operations.restore_operation_task",
    "operations.preview_campus_income", "operations.confirm_campus_income",
    "operations.preview_xiyou_orders", "operations.confirm_xiyou_orders",
    "operations.confirm_income_feed",
    # Keep external source configuration in the administrator's dedicated forms.
    "cs_workbench.consult_source_get", "cs_workbench.consult_source_put",
    "cs_workbench.xft_source_get", "cs_workbench.xft_source_put", "finance_ledgers.sources",
    # Finance import is a dedicated human workflow. Its Pi worker only proposes mappings and rows.
    "operating.projects", "operating.statement", "operating.template", "operating.upload",
    "operating.create", "operating.delete", "operating.assign", "operating.restore",
    "finance_ledgers.schema", "finance_ledgers.entries", "finance_ledgers.allocate", "finance_ledgers.preview",
    "finance_ledgers.history", "finance_ledgers.draft", "finance_ledgers.review", "finance_ledgers.confirm",
    "finance_ledgers.delete_entry", "finance_ledgers.revoke_preview", "finance_ledgers.revoke_import",
    "source_checks.finance_sources", "source_checks.save_source", "source_checks.start_read", "source_checks.read_status",
    "source_checks.verify_source", "source_checks.robot_state", "source_checks.save_robot",
    # Source access, model-assisted mapping and publication require the dedicated reviewed workflow.
    "wecom_sync.detail", "wecom_sync.search", "wecom_sync.inspect", "wecom_sync.create",
    "wecom_sync.edit_mapping", "wecom_sync.settings", "wecom_sync.start", "wecom_sync.runs",
    "wecom_sync.run", "wecom_sync.finance_draft", "wecom_sync.start_analysis", "wecom_sync.analysis_status",
    "wecom_sync.original", "operations.sync_warehouse_wecom_report",
    # Shared financial snapshots use the explicitly scoped operations workspace.
    "arrears.arrears_overview", "arrears.arrears_options", "arrears.arrears_ledger", "arrears.arrears_ledger_source",
    "arrears.configure_arrears_ledger_source", "arrears.refresh_arrears_ledger", "arrears.arrears_tasks",
    "arrears.create_arrears_task", "arrears.verify_arrears_edit", "arrears.update_arrears_task", "arrears.delete_arrears_task",
    "arrears.arrears_workbook_sheets", "arrears.arrears_workbook_sheet", "arrears.arrears_workbook_check",
    "arrears.arrears_workbook_status",
}
LABELS = {
    "list_competitor_projects": "查询学校、对手与合同到期情况",
    "competitor_project_detail": "读取对手合同与历次动态",
    "create_competitor_project": "登记竞争对手项目",
    "edit_competitor_project": "修改对手项目基本信息",
    "append_competitor_update": "追加竞争对手项目动态",
    "monthly_orders": "查询项目工单月度汇总、接单与完成时间",
    "key_project_options": "查询重点项目负责人选项", "create_key_project": "新建重点项目与准备完成计划",
    "key_project_detail": "读取重点项目任务、阶段节点、进展风险与开票回款", "edit_key_project": "调整重点项目资料与准备完成日期",
    "create_key_task": "安排重点项目任务与阶段节点", "key_task_detail": "读取重点项目任务进展与过程记录",
    "edit_key_task": "调整重点项目任务计划", "key_task_feedback": "记录重点项目任务执行、问题和节点完成情况",
    "warehouse": "查询仓库在库、在运营和已报废设备数量与流转记录", "stock_movement": "登记出入库、退库或设备报废",
    "maintenance_records": "查询运营设备运维、欠费、回款或客户资料维护", "maintenance_history": "读取运营维护过程记录",
    "create_maintenance": "新增项目运营维护记录", "update_maintenance": "更新本人负责的运营维护进展",
    "overdue_collection_nodes": "查看已超时未反馈的回款合同节点", "save_collection_reminder": "设置回款日周反馈节点及负责人管理者自动提醒",
    "role_members": "查角色实名名单", "effective_permissions": "查指定人员有效权限",
    "signing": "查询累计、本月、本周和今日签约统计",
    "collection_board": "查询应收余额和回款负责人", "follow_up": "登记回款跟进或催办",
    "operation_digest": "查询运营项目周报、月报或个人工作总结",
    "personal_work": "查看我的项目、待反馈、待回复、待审核和最近进展",
    "member_visibility": "查询项目成员可见分区", "save_member_visibility": "设置指定项目成员可见内容与任务范围",
    "project_controls": "查询企微提醒、关键汇报成员和关联经费项目", "save_project_controls": "设置项目提醒、自动汇报对象和经费关联",
    "outreach_goals": "查询年度目标学校及负责人跟进情况", "save_outreach_goal": "安排或调整年度学校开拓目标并关联任务",
    "income_board": "按年度、区域和月周日查看校园实际营收", "project_funds": "按原权限查看运营项目关联经费与审批",
    "save_school_region": "设置学校所属区域", "preview_income_feed": "预览日营收接口批次及差异",
    "saved_digests": "查询已保存的运营报告版本", "saved_digest": "读取指定历史运营报告",
    "generate_digest": "生成并保存个人或项目文字周月报", "digest_settings": "查询运营报告自动生成安排",
    "save_digest_settings": "设置项目自动周报月报", "discuss_task": "在任务或节点提出要求、定向留言或本人回复",
    "visits": "读取学校实际跟进记录", "add_visit": "登记学校实际拜访和下一步",
    "transition_school": "核对依据后将目标学校转为已签约或运营", "source_reconciliation": "逐行核对企微来源与当前合同台账差异",
    "draft_proposal": "使用项目产品库生成学校方案初稿",
    "add_project_members": "批量加入运营项目成员", "pause_follow": "暂停或恢复重点项目跟进",
    "monthly_plan": "查询负责人月度任务表和未完成原因", "review_operation_task": "部门或公司审核自行安排的任务",
    "submit_operation_delay_reason": "提交任务延期原因", "review_operation_delay": "认可或退回任务延期原因",
    "list_operations": "查询运营项目与当前待办", "create_operation": "新建运营项目", "operation_detail": "读取运营项目任务与学校资料",
    "edit_operation": "修改运营项目", "operation_tasks": "查询重点任务和我的任务", "operation_task": "读取任务节点和反馈记录",
    "create_operation_task": "布置运营任务", "edit_operation_task": "调整任务安排", "operation_feedback": "提交任务进展反馈",
    "operation_brief": "汇总运营项目进展", "draft_feedback": "整理反馈草稿", "save_operation_member": "设置项目团队权限",
    "project_progress_history": "查看项目进度记录与计划完成日期", "record_project_progress": "仅登记项目历史说明",
    "record_project_progress_entries": "填写项目进度及可跟踪的负责人计划",
    "remove_operation_member": "移除项目成员", "product_library": "查询可用设备产品库", "create_school": "登记项目学校",
    "edit_school": "更新学校跟进和投入", "school_history": "查询学校客户跟进记录", "create_product": "登记设备产品", "edit_product": "更新产品资料",
    "add_school_equipment": "登记学校设备投入", "edit_school_equipment": "修正学校设备投入",
    "add_school_income": "登记学校每日收入", "edit_school_income": "修正学校每日收入",
    "list_contracts": "查询合同", "create": "新增记录", "update": "更新记录", "detail": "查看详情",
    "options": "查询选项与人员编码", "export": "导出文件", "archive": "归档合同原件", "save_plans": "维护回款计划",
    "add_payment": "登记合同回款", "list_expenses": "查询报销单", "stats": "查询汇总", "allocate": "归集报销项目",
    "import_flow": "导入银行流水", "workbench": "查询待核对流水", "suggestions": "查询核对建议",
    "candidates": "查询候选记录", "match": "确认流水匹配", "unmatch": "撤销流水匹配", "auto_match": "批量核对流水",
    "generate": "生成报告", "regenerate_all": "更新全部报表", "types": "查询可生成报表类型", "profit": "查询项目利润",
    "profit_trend": "查询利润趋势", "profit_project": "查询项目利润明细", "versions": "查询历史版本",
    "overview": "查询概览", "compare": "经营指标对比", "get_targets": "查询回款目标", "set_targets": "设置回款目标",
    "morning": "生成经营晨报预览", "summary": "查询统计摘要", "remind": "发送汇报催交通知", "sync": "同步外部数据",
    "list_projects": "查询项目", "create_project": "新建项目", "generate_weekly": "生成项目周报", "export_weekly": "导出项目周进度",
    "set_key": "标记重点项目", "milestones": "查询项目节点", "add_ms": "新增项目节点", "edit_ms": "更新项目节点",
    "del_ms": "删除项目节点", "reorder": "调整节点顺序", "move": "移动节点", "milestone_action": "查询或更新项目进度",
    "feedback": "登记项目进展反馈", "list_intel": "查询竞品情报", "create_intel": "登记竞品情报", "update_intel": "更新情报",
    "get_intel": "读取情报", "delete_intel": "删除情报", "intel_brief": "生成情报简报", "generate_review": "生成项目复盘",
    "update_review": "编辑复盘", "get_review": "读取复盘", "export_review": "导出复盘", "funnel": "查询商机漏斗",
    "advance": "推进商机阶段", "contract_draft": "生成合同草稿", "history": "查询流转历史", "owners": "查询人员业绩",
    "trend": "查询趋势", "board": "查询运营看板", "preview": "预览数据清洗结果", "remap": "调整数据列映射", "import_": "导入已清洗数据",
    "report": "生成清洗报告", "cancel": "取消清洗任务", "employees": "查询员工", "import_attendance": "导入考勤",
    "recheck": "重新核对考勤", "crosscheck": "核对人员与考勤一致性", "exceptions": "查询考勤异常", "analysis_ppt": "生成人力分析 PPT",
    "alerts": "查询到期预警", "alerts_scan": "扫描人事预警", "alert_handle": "处理人事预警", "doc_generate": "生成人事文书草稿",
    "doc_pack": "生成入职材料包", "doc_minutes": "生成沟通纪要", "risk_check": "检查文书风险", "recruit_jd": "生成岗位说明",
    "recruit_screen": "整理简历与岗位要求的匹配信息", "cand_stage": "更新候选人阶段", "cand_interview": "生成面试资料",
    "cand_offer": "生成录用文书草稿", "qa": "回答员工制度问题", "my_profile": "查询我的人事信息", "register": "登记客服工单",
    "tickets": "查询工单", "ticket": "查看工单详情", "set_status": "更新状态", "refresh_suggestion": "生成排查建议",
    "adopt": "标记辅助回复采纳", "attribution": "分析客服归因", "make_report": "生成客服分析报告", "upload": "上传业务资料",
    "create_text": "创建文本资料", "start_check": "开始标书合规检查", "reply": "补充合规检查回答", "bid_check": "执行标书合规检查",
    "checks": "查询合规检查", "export_check": "导出检查报告", "export_generation": "导出生成方案", "library": "查询售前资料库",
    "search": "检索知识库", "doc": "读取文档", "docs": "查询文档", "categories": "查询知识分类", "users": "查询账号",
    "roles": "查询角色", "set_roles": "调整账号角色", "update_role": "调整角色权限", "upsert_dict": "维护系统字典",
    "jobs": "查询任务", "run_job": "运行后台任务", "audit": "查询操作审计", "approvals": "查询审批归集队列", "retry_approval": "重试审批登记",
    "addressbook_sync": "同步企业通讯录", "my_notifications": "查询我的通知", "mark_read": "标记通知已读", "patch_tool": "调整工具授权",
    "company_directory_status": "检查公司通讯录授权状态", "preview_addressbook": "预览真实公司人员与账号变更",
    "batches": "查询本人资料导入进度", "batch": "查看资料识别与入库状态", "confirm_kb": "确认资料分类与可见范围并提交知识库",
    "to_clean": "准备资料台账清洗预览", "to_kb": "将资料改为知识库文档", "to_pool": "交给授权整理人处理",
    "dismiss": "标记资料已处理但不入库", "withdraw": "撤回资料与关联入库结果", "retry": "重新识别未完成的资料",
    "doc_chunks": "分页读取知识文档完整正文与出处",
    "analyze": "用小聚整理资料并准备具体导入清单",
    "decision": "确认或拒绝小聚已整理的具体导入清单",
    "limits": "读取资料上传和压缩包限额",
    "wecom_status": "检查本人企微资料接入状态", "wecom_search": "搜索本人的企微微盘和在线资料",
    "wecom_preview": "读取企微原件或在线正文生成本人预览", "wecom_source": "查询本人企微读取进度",
    "wecom_confirm": "确认保存企微快照并进入资料审核或台账清洗",
    "invoices": "查询开票和已开票未收款", "receipts": "查询已确认到账及待匹配收款", "allocations": "查询发票核销明细",
    "record_invoice": "登记实际发票", "issue": "确认实际开票", "correct": "更正或红冲发票", "record_receipt": "登记实际到账收款",
    "assign": "将待匹配收款关联到合同", "void": "撤销已登记的到账收款", "sources": "查询开票收款来源核对队列",
    "source_status": "查询开票收款同步状态", "apply": "核对一条开票收款来源并入账", "apply_batch": "批量核对开票收款来源并入账",
    "me": "查询本人的账号和工作台偏好", "save_preferences": "设置工作台卡片排序和显示",
    "kinds": "查看可以发起的审批类别", "put_config": "维护审批模板配置", "submit": "发起企业微信报销或合同审批",
    "customers": "查询企微客户联系人", "get_catalog": "查找企微官方接口", "get_item": "读取企微官方接口说明",
    "credentials": "检查已配置的企微授权", "test_credential": "测试已有企微授权", "call": "调用指定企业微信官方接口", "calls": "查询企业微信接口调用记录",
    "sync_status": "查看本人企微待办日程同步状态", "sync_run": "同步本人企微待办和日程", "sync_items": "查询已同步的本人待办和日程", "unbind": "解除本人的企业微信连接",
    "dicts": "查询系统字典和口径", "datasources": "查询数据源状态", "job_logs": "查询定时任务执行日志",
    "review_approval": "确认审批登记差异已核对", "wecom_menu_preview": "预览企业微信应用菜单", "wecom_menu_push": "发布企业微信应用菜单",
    "my_approvals": "查询我的审批", "my_expenses": "查询我的报销", "cards": "读取工作台卡片", "schemes": "查询工作台布局方案",
    "monthly": "读取月度经营汇总", "templates": "查询导入模板", "accounts": "查询账目账户", "imports": "查询流水导入批次",
    "import_detail": "查看流水导入批次详情", "list_flows": "查询银行流水", "flow_detail": "查看银行流水详情", "view": "查询出纳日记账",
    "batch_detail": "查看财务同步批次", "re_reconcile": "重新核对同步凭证", "consistency": "查询财务凭证对账一致性",
    "vouchers": "查询财务凭证", "supply": "查询凭证同步状态", "balances": "查询科目余额", "tax_list": "查询税务申报记录",
    "tax_upload": "导入税务申报数据", "costs": "查询项目成本", "cost_create": "登记项目成本", "cost_update": "更正项目成本", "cost_delete": "删除项目成本",
    "list_reports": "查询已有报表", "project_sources": "查询项目历史财务报表来源", "project_source": "查看项目历史财务报表和核对差异",
    "logs": "查看项目节点操作记录", "project_weekly": "查询项目周进度", "events": "查询重点项目事件", "add_feedback": "登记重点项目反馈",
    "list_feedback": "查询重点项目反馈", "generate_report": "生成重点项目报告", "report_detail": "查看报告详情", "report_download": "下载报告",
    "list_reviews": "查询项目复盘", "list_": "查询业务记录列表", "get_one": "读取商机详情", "board_export": "导出经营业绩明细", "reports": "查询历史报告",
    "detect_target": "识别表格适用的业务台账", "job": "查看清洗任务明细", "get_rule": "查询考勤规则", "put_rule": "更新考勤核对规则",
    "put_template": "维护考勤导入模板", "pull_wecom_attendance": "拉取企微打卡记录", "periods": "查询可用考勤月份", "analysis": "查询人力分析",
    "alerts_rule": "设置人事提醒规则", "doc_types": "查询文书类型", "recruit_funnel": "查询招聘进度漏斗", "qa_suggestions": "查看常见制度问题",
    "meta": "查询业务选项", "kpi": "查询客服工单指标", "delete_doc": "删除文档", "check": "查看标书合规检查详情",
    "generations": "查询已有方案", "generation": "读取方案详情", "tree": "查询知识库分类树", "create_category": "新建知识分类",
    "update_category": "修改知识分类", "delete_category": "删除知识分类", "suggest": "识别文档分类和标签", "new_version": "上传知识文档新版本",
    "update_doc": "编辑知识文档及可见范围", "review": "审核知识文档", "wecom_sources": "查询企微资料导入历史", "batch_text": "读取资料识别正文",
    "server": "查看 WorkBuddy 服务状态", "tools": "查询已授权工具目录", "sync_tools": "同步 WorkBuddy 工具目录",
}

ROUTE_LABELS = {
    "cs_workbench.consult_summary": "日常咨询汇总与分类统计",
    "cs_workbench.consult_records": "日常咨询记录明细",
    "cs_workbench.consult_pending": "待处理的日常咨询",
    "cs_workbench.xft_summary": "校付通咨询总汇",
    "cs_workbench.xft_records": "校付通咨询记录明细",
    "cs_workbench.performance": "客服绩效月度统计",
    "cs_workbench.alarm_entry": "查询一键报警欠费催收入口",
    "business_workbook.collection_receipt_review": "查询回款到账疑点与核实进度",
    "business_workbook.save_collection_receipt_review": "确认回款疑点处理意见",
    "record_followups.linked_record": "查看通知关联的跟进记录",
    "record_followups.history": "查看业务记录的留言、办理要求和进展",
    "record_followups.recipients": "查询可查看此记录的跟进接收人",
    "record_followups.add": "提交业务留言、办理要求、回复或进展",
    "role_members": "查角色实名名单", "effective_permissions": "查指定人员有效权限",
    "signing": "查询累计、本月、本周和今日签约统计",
    "collection_board": "查询回款情况、未收金额、本月已回款及当月/次月预估回款金额", "follow_up": "登记回款跟进或催办",
    "business_workbook.page": "查询经营业绩、回款情况（全部金额/未收/当月与次月预估回款金额）、商机与招标在建台账",
    "business_workbook.collection_period_projects": "查询当月预估回款金额或次月预估回款金额对应项目清单",
    "business_workbook.collection_project_report": "查看单个项目回款报告与原表预估回款计划",
    "business_workbook.contract_detail": "查看经营业绩合同详情",
    "business_workbook.collection_detail": "查看回款合同详情",
    "business_workbook.contract_report_query": "按自然语言提问生成经营业绩统计报表或合同清单",
    "business_workbook.collection_item_execution": "查看回款项目执行情况、存在问题与过程记录",
    "business_workbook.collection_progress_brief": "逐笔回款汇报，查询每份合同的实收、跟进进展、未收原因和下一步",
    "business_workbook.project_tracking_history": "查看商机、招标和在建项目的跟踪反馈与过程记录",
    "business_workbook.record_project_feedback": "填写商机、招标或在建项目的进展与下一步",
    "business_workbook.collection_summary_report": "生成回款情况与跟进进展阶段性文字总结",
    "business_workbook.list_collection_reports": "查询已留档的回款阶段性总结报告",
    "business_workbook.get_collection_report": "读取指定回款阶段性总结留档报告",
    "operation_digest": "查询运营项目周报、月报或个人工作总结",
    "draft_proposal": "使用项目产品库生成学校方案初稿",
    "add_project_members": "批量加入运营项目成员", "pause_follow": "暂停或恢复重点项目跟进",
    "receivables.allocate": "核销到账与发票", "receivables.template": "下载开票收款导入模板", "receivables.upload": "上传开票收款来源表",
    "receivables.invoice_detail": "查询单张发票与已核销金额", "receivables.receipt_detail": "查询单笔到账及核销余额", "receivables.source_detail": "查看一条来源记录与版本",
    "wecom_approval.template": "读取审批模板和必填控件", "wecom_external.overview": "查看企微客户联系授权与客户统计",
    "wecom_console.overview": "查看接口目录和授权概览", "operations.options": "查询项目团队、可分派人员和审核人",
    "opportunities.list_": "查询商机与客户", "kb.archive": "下架知识文档", "journal.delete": "删除日记账记录",
}
MCP_IMPLS = {
    "fin.daily_expense_report": "t_daily_expense", "fin.project_profit": "t_project_profit",
    "fin.bank_flow_sync": "t_bank_flow_sync", "oa.pending_approvals": "t_pending_approvals",
    "crm.contract_register": "t_contract_register", "board.executive_daily": "t_executive_daily",
    "board.compare": "t_compare", "kb.search": "t_kb_search", "kb.bid_check": "t_bid_check",
    "hr.attendance_summary": "t_attendance", "proj.milestone_update": "t_milestone",
    "cs.ticket_register": "t_ticket", "market.weekly_report": "t_market_weekly",
    "ops.project_status": "t_ops_status", "ops.task_create": "t_ops_create", "ops.task_feedback": "t_ops_feedback", "ops.task_review": "t_ops_review",
}


def _expr(node, p, bindings):
    if isinstance(node, ast.Constant): return node.value
    if isinstance(node, ast.Name): return bindings.get(node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "p" and node.attr == "is_admin": return p.is_admin
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "p" and node.func.attr in {"can", "has_menu"}:
        key = _expr(node.args[0], p, bindings) if node.args else None
        return getattr(p, node.func.attr)(key) if isinstance(key, str) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _expr(node.operand, p, bindings); return not value if isinstance(value, bool) else None
    if isinstance(node, ast.BoolOp):
        values = [_expr(item, p, bindings) for item in node.values]
        if isinstance(node.op, ast.Or): return True if True in values else False if all(v is False for v in values) else None
        return False if False in values else True if all(v is True for v in values) else None
    return None


@lru_cache(maxsize=300)
def _body(func):
    try: return ast.parse(textwrap.dedent(inspect.getsource(func))).body[0].body
    except (OSError, TypeError, SyntaxError): return []


def _source_allowed(func, p, bindings=None, depth=0):
    if depth > 2: return True
    bindings = bindings or {}
    for statement in _body(func):
        if isinstance(statement, ast.If) and any(isinstance(item, ast.Raise) for item in statement.body):
            if _expr(statement.test, p, bindings) is True: return False
        call = statement.value if isinstance(statement, ast.Expr) else None
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id.startswith("_"):
            helper = func.__globals__.get(call.func.id)
            if inspect.isfunction(helper) and helper.__module__.startswith("app.api."):
                params = list(inspect.signature(helper).parameters)
                args = {name: _expr(value, p, bindings) for name, value in zip(params, call.args) if name != "p"}
                if not _source_allowed(helper, p, args, depth + 1): return False
    return True


def _guards(dependency):
    groups, buttons = [], []
    def walk(item):
        if inspect.isfunction(item.call):
            closure = inspect.getclosurevars(item.call).nonlocals
            if "menus" in closure: groups.append(tuple(closure["menus"]))
            if "button" in closure: buttons.append(closure["button"])
        for child in item.dependencies: walk(child)
    walk(dependency)
    return groups, buttons


def resolve(schema, components, seen=()):
    if isinstance(schema, list): return [resolve(v, components, seen) for v in schema]
    if not isinstance(schema, dict): return schema
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return {} if name in seen else resolve(components.get(name, {}), components, (*seen, name))
    return {key: resolve(value, components, seen) for key, value in schema.items() if key not in {"examples"}}


def _effect(module, method, path, name):
    if method == "GET": return "query"
    if method == "DELETE": return "confirm"
    if module in {"record_followups", "competitor_projects"}: return "confirm"
    if module == "business_workbook" and name in {"save_collection_reminder", "save_collection_receipt_review"}: return "confirm"
    if module == "operations":
        return "query" if name in {"draft_feedback", "draft_proposal"} else "confirm"
    if module == "market" and name in {"create_key_project", "edit_key_project", "create_key_task", "edit_key_task", "key_task_feedback"}: return "confirm"
    if module == "imports" and name in {"wecom_search", "wecom_preview"}: return "query"
    if module == 'imports' and name in {'upload', 'analyze'}: return 'execute'
    if module in {"admin", "mcp_config", "contracts", "journal", "expenses", "finance_data", "imports", "receivables", "collections", "wecom_approval"}: return "confirm"
    if module == "market" and name == "pause_follow": return "confirm"
    if module == "wecom_console": return "query" if name == "test_credential" else "confirm"
    if module == "kb" and name in {"update_doc", "review", "archive", "create_category", "update_category"}: return "confirm"
    if module == "flows": return "confirm"
    if path.endswith("/remind") or (module == "hr" and ("/rule" in path or "/template" in path or "/alerts/scan" in path or "/candidates/" in path and path.endswith("/stage"))): return "confirm"
    if module == "clean" and path.endswith("/import"): return "confirm"
    if name in {"qa", "risk_check", "contract_report_query", "collection_summary_report"}: return "query"
    return "execute"


@dataclass
class Operation:
    id: str
    module: str
    title: str
    source: str
    effect: str
    path: str = ""
    method: str = ""
    page: str = ""
    schema: dict = field(default_factory=dict)
    route: Any = None
    groups: list = field(default_factory=list)
    buttons: list = field(default_factory=list)
    mcp_code: str = ""
    impl: Any = None
    params_model: Any = None
    cli_method: str = ""
    connection_id: str = ""

    def allowed(self, p, mcp_rows):
        if self.module == "receivables" and p.data_scope != "all": return False
        if any(not any(p.has_menu(menu) for menu in group) for group in self.groups): return False
        if any(not p.can(button) for button in self.buttons): return False
        if self.route and not _source_allowed(self.route.endpoint, p): return False
        if self.mcp_code:
            row = mcp_rows.get(self.mcp_code)
            if not row or not row.enabled: return False
            roles = set(row.allowed_roles or [])
            return "*" in roles or p.is_admin or bool(roles & set(p.role_codes)) or p.dept_code in roles
        return True

    def brief(self):
        return {"operation_id": self.id, "title": self.title, "area": MODULES.get(self.module, (self.module,))[0],
                "effect": self.effect, "needs_confirmation": self.effect == "confirm", "page": self.page,
                "supports_files": self.schema.get("content_type") == "multipart/form-data"}


@lru_cache(maxsize=1)
def operations():
    from app.main import app
    from app.mcp_server import server
    routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/v1/")
              and r.endpoint.__module__.rsplit(".", 1)[-1] in MODULES
              and f"{r.endpoint.__module__.rsplit('.', 1)[-1]}.{r.name}" not in ROUTE_EXCLUSIONS]
    docs = get_openapi(title="小聚业务", version="1", routes=routes)
    components = docs.get("components", {}).get("schemas", {})
    result = {}
    for route in routes:
        module = route.endpoint.__module__.rsplit(".", 1)[-1]
        for method in sorted(route.methods):
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}: continue
            data = docs["paths"][route.path][method.lower()]
            op_id = f"{module}.{route.name}"
            if op_id in result: op_id += "." + hashlib.sha256((method + route.path).encode()).hexdigest()[:8]
            content = data.get("requestBody", {}).get("content", {})
            content_type = next(iter(content), "application/json")
            params = {"path": {"type": "object", "properties": {}}, "query": {"type": "object", "properties": {}}}
            for parameter in data.get("parameters", []):
                location = parameter["in"]
                if location not in params: continue
                params[location]["properties"][parameter["name"]] = resolve(parameter["schema"], components)
                if parameter.get("required"): params[location].setdefault("required", []).append(parameter["name"])
            for part in params.values(): part["additionalProperties"] = False
            schema = {**params, "body": resolve(content.get(content_type, {}).get("schema", {}), components),
                      "body_required": data.get("requestBody", {}).get("required", False), "content_type": content_type}
            # 多个反馈接口通过 Depends 接收 JSON 或带附件的表单，默认 OpenAPI 可能没有 body。
            for dep in route.dependant.dependencies:
                model = getattr(dep.call, "feedback_model", None)
                if model is not None:
                    from app.api.feedback_payload import attachment_request_schema
                    body = attachment_request_schema(model)["requestBody"]["content"]["application/json"]["schema"]
                    schema.update(body=body, body_required=True, content_type="application/json")
                    break
            if op_id == "wecom_console.call":
                # The model cannot grant its own approval. The executor injects it after the user's click.
                schema["body"]["properties"].pop("confirm", None)
                schema["body"]["additionalProperties"] = False
            groups, buttons = _guards(route.dependant)
            title = MODULES[module][0] + " · " + (ROUTE_LABELS.get(op_id) or LABELS.get(route.name) or data["summary"])
            page = MODULES[module][1]
            if module == "cs_workbench":
                if route.name.startswith("xft_"): page = "/service/xft"
                elif route.name == "performance": page = "/service/performance"
                elif route.name == "alarm_entry": page = "/service"
            elif route.path.startswith("/api/v1/business-workbook/collections/"): page = "/collections"
            elif route.path.startswith("/api/v1/reports/profit"): page = "/profit"
            elif route.path.startswith("/api/v1/market/intel"): page = "/intel"
            elif route.path.startswith("/api/v1/market/reviews"): page = "/reviews"
            result[op_id] = Operation(op_id, module, title, "api", _effect(module, method, route.path, route.name),
                                     route.path, method, page, schema, route, groups, buttons)
    mcp_modules = {"fin": "reports", "oa": "portal", "crm": "contracts", "board": "board", "kb": "kb", "hr": "hr", "proj": "projects", "cs": "service", "market": "market", "ops": "operations"}
    for code, function_name in MCP_IMPLS.items():
        impl = getattr(server, function_name)
        fields = {name: (param.annotation if param.annotation is not inspect.Parameter.empty else Any,
                         param.default if param.default is not inspect.Parameter.empty else ...)
                  for name, param in inspect.signature(impl).parameters.items() if name not in {"db", "p"}}
        params_model = create_model("Xiaoju_" + code.replace(".", "_"), **fields)
        if code == "ops.task_feedback":
            from app.schemas.operations import FeedbackIn
            params_model = create_model("OpsFeedbackConfirmation", __base__=FeedbackIn, task_id=(int, ...))
        module = mcp_modules[code.split(".")[0]]
        effect = "confirm" if code in {"fin.bank_flow_sync", "crm.contract_register", "proj.milestone_update", "ops.task_create", "ops.task_feedback", "ops.task_review"} else "query" if code in {"oa.pending_approvals", "board.compare", "kb.search", "ops.project_status"} else "execute"
        op_id = "mcp." + code
        result[op_id] = Operation(op_id, module, server.TOOL_META[code]["name"], "mcp", effect,
                                  page=MODULES[module][1], schema={"path": {"type": "object", "additionalProperties": False},
                                  "query": {"type": "object", "additionalProperties": False}, "body": params_model.model_json_schema(),
                                  "content_type": "application/json", "body_required": bool(params_model.model_json_schema().get("required"))},
                                  mcp_code=code, impl=impl, params_model=params_model)
    result["attachments.preview"] = Operation("attachments.preview", "portal", "预览本人上传的业务文件", "attachment", "query", page="/",
        schema={"path": {"type": "object", "additionalProperties": False}, "query": {"type": "object", "additionalProperties": False},
                "body": {"type": "object", "properties": {
                    "file_id": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
                    "page": {"type": "integer", "minimum": 1, "maximum": 10000, "description": "页码，从 1 起。表格每页 12 行"},
                    "sheet": {"type": "integer", "minimum": 0, "maximum": 999, "description": "工作表序号，从 0 起"},
                }, "required": ["file_id"], "additionalProperties": False},
                "content_type": "application/json", "body_required": True})
    return result


def available(p, db):
    rows = {row.tool_code: row for row in db.scalars(select(McpTool))}
    result = {key: op for key, op in operations().items() if op.allowed(p, rows)}
    from app.services import wecom_cli_service
    result.update(wecom_cli_service.operations(p.id))
    return result


def get(operation_id, p, db):
    permitted = available(p, db)
    op = permitted.get(operation_id) or operations().get(operation_id)
    if not op: raise not_found("业务功能")
    if operation_id not in permitted: raise forbidden("当前账号无权执行该业务功能")
    return op
