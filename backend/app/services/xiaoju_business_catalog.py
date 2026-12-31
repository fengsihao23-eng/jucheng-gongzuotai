"""从现有业务路由生成小聚能力目录，沿用菜单、按钮与服务内的数据权限。"""
import ast
from collections import OrderedDict
import hashlib
import inspect
import json
import textwrap
import threading
import time
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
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
    "hikvision_monitor": ("海康视频巡检", "/technical-orders/hikvision"),
    "organizer": ("小聚整理", "/account?organize=1"),
    "vehicles": ("车辆管理", "/hr?tab=vehicles"),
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
    "reports.change_profit_position", "operating.reconcile",
    "operations.sports_report_feed", "operations.sync_sports_report",  # 双站只读接口及绑定人手动同步
    "kb.direct",
    "kb_sharing.policy", "kb_sharing.update_policy", "kb_sharing.requests", "kb_sharing.create",
    "kb_sharing.choices", "kb_sharing.decision", "kb_sharing.read",
    "organizer.mine", "organizer.run", "organizer.decision",
    "vehicles.intake", "vehicles.run_intake", "vehicles.confirm_intake",
    "imports.revise", "imports.wecom_revise",
    "vehicles.export_vehicle",  # 原始车队明细仅通过实时鉴权的页面导出。
    "imports.wecom_attach", "imports.wecom_discover", "imports.wecom_batches", "imports.wecom_batch",
    "imports.wecom_decision", "imports.wecom_retry",
    # 部门档案仅通过服务器生成的本人核对卡操作，模型不能调用终审接口。
    "hr_entries.roster_preview", "hr_entries.roster_read", "hr_entries.roster_revise", "hr_entries.roster_confirm",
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
    "business_workbook.edit_collection_project", "business_workbook.edit_performance_project",  # 密码仅在本人操作的页面提交。
    "admin.delete_user", "admin.delete_dict", "record_deletions.remove_record",
    "contracts.delete_sync_source", "finance_data.cost_delete", "imports.withdraw", "journal.delete",
    "kb.delete_category", "kb.delete_doc", "market.delete_intel", "market.delete_key_project", "market.remove_key_project_member",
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
    # Hikvision collector pairing/upload, participant management, workbook export and manual claims stay in dedicated UI.
    "hikvision_monitor.pairing", "hikvision_monitor.revoke_collector",
    "hikvision_monitor.enroll_collector", "hikvision_monitor.receive_patrol",
    "hikvision_monitor.workbook", "hikvision_monitor.claim_record",
    "hikvision_monitor.participants", "hikvision_monitor.participant_options",
    "hikvision_monitor.add_participant", "hikvision_monitor.remove_participant",
    # 小聚专属子路由（记忆/角色/主动早报/治理观测与一级 Wiki 工具）独立管理，不通过通用业务目录反射。
    "kb_wiki.get_wiki_graph", "kb_wiki.get_doc_links", "kb_wiki.compile_draft", "kb_wiki.run_wiki_lint",
    "kb_wiki.list_user_memories", "kb_wiki.save_user_memory", "kb_wiki.patch_user_memory",
    "kb_wiki.delete_user_memory", "kb_wiki.clear_user_memories",
    "xiaoju_personas.list_personas_and_templates", "xiaoju_personas.create_slash_template",
    "xiaoju_personas.delete_slash_template", "xiaoju_personas.get_proactive_subscription",
    "xiaoju_personas.put_proactive_subscription", "xiaoju_personas.trigger_proactive_preview",
    "xiaoju_governance.governance_overview", "xiaoju_governance.governance_audit_verify",
}
LABELS = {
    "list_competitor_projects": "查询学校、对手与合同到期情况",
    "competitor_project_detail": "读取对手合同与历次动态",
    "create_competitor_project": "登记竞争对手项目",
    "edit_competitor_project": "修改对手项目基本信息",
    "append_competitor_update": "追加竞争对手项目动态",
    "monthly_orders": "查询项目工单月度汇总、接单与完成时间",
    "key_monthly_tasks": "按负责人查询重点项目月度任务与完成情况",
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
    "alerts_rule": "设置人事提醒规则", "doc_types": "查询文书类型", "doc_targets": "查询可生成文书的员工", "recruit_funnel": "查询招聘进度漏斗", "qa_suggestions": "查看常见制度问题",
    "meta": "查询业务选项", "kpi": "查询客服工单指标", "delete_doc": "删除文档", "check": "查看标书合规检查详情",
    "generations": "查询已有方案", "generation": "读取方案详情", "tree": "查询知识库分类树", "create_category": "新建知识分类",
    "update_category": "修改知识分类", "delete_category": "删除知识分类", "suggest": "识别文档分类和标签", "new_version": "上传知识文档新版本",
    "update_doc": "编辑知识文档及可见范围", "review": "审核知识文档", "wecom_sources": "查询企微资料导入历史", "batch_text": "读取资料识别正文",
    "server": "查看 WorkBuddy 服务状态", "tools": "查询已授权工具目录", "sync_tools": "同步 WorkBuddy 工具目录",
}

ROUTE_LABELS = {
    "admin.get_gpcg_config": "查看阳江政府采购日报配置",
    "admin.update_gpcg_config": "调整阳江政府采购日报配置",
    "hikvision_monitor.schools": "查看学校点位与设备在线状态",
    "hikvision_monitor.workflow_batch": "批量更新巡检处理状态",
    "hikvision_monitor.workflow_record": "更新巡检处理状态",
    "wecom_sync.modules": "查询已授权的企微同步模块",
    "wecom_sync.records": "查询企微已同步记录", "wecom_sync.related": "查询企微同步记录的关联数据",
    "wecom_approval.records": "查询审批台账", "wecom_approval.record_detail": "查看审批单详情",
    "contracts.sync_sources": "查询本人合同同步来源", "contracts.save_sync_source": "保存本人合同同步设置",
    "contracts.sync_preview": "核对合同来源差异", "contracts.sync_apply": "按核对结果更新合同台账",
    "contracts.workbooks": "查询可见的合同工作簿", "contracts.configure_workbook": "配置合同工作簿来源",
    "contracts.workbook_detail": "查看工作簿与工作表清单", "contracts.workbook_rows": "查询工作簿原始记录",
    "contracts.workbook_export": "导出工作簿快照", "contracts.sync_workbook": "检查合同工作簿更新",
    "contracts.link_workbook_row": "核对工作簿记录与业务台账的对应关系",
    "submissions.sync_state": "查看汇报同步状态和最近提交时间",
    "business_workbook.operations_performance_view": "查询运营项目月度业绩",
    "business_workbook.sync_operations_performance": "检查运营项目业绩更新",
    "business_workbook.project_archives": "查询商机、招标与在建项目归档",
    "business_workbook.synchronize": "检查经营表格更新", "business_workbook.sporadic_receipts": "查询零星回款明细",
    "business_workbook.collection_followup_history": "查看合同的回款跟进历史",
    "business_workbook.collection_followup": "查看回款跟进要求与进展",
    "collections.monthly_receipts": "查询本月实际回款", "collections.sporadic_projects": "查询零星回款项目",
    "collections.collection_summary": "汇总回款情况", "collections.sporadic_options": "查询零星回款项目负责人选项",
    "collections.create_sporadic_project": "登记零星回款项目", "collections.edit_sporadic_project": "修改零星回款项目",
    "collections.item": "查看合同回款计划明细",
    "projects.project_tasks": "查询项目任务与进展", "projects.project_task_options": "查询项目任务的可选负责人",
    "projects.project_task_detail": "查看项目任务详情与历史记录", "projects.create_project_task": "新建项目任务",
    "projects.update_project_task": "修改项目任务", "projects.project_task_feedback": "提交项目任务反馈",
    "market.add_key_project_team": "添加项目团队成员",
    "operations.operations_performance_income": "查看项目月度实际收入", "operations.daily_receipts": "查询项目每日收款明细",
    "operations.sports_report": "查看体育综合售后处理登记及跳绳问题年、月汇总",
    "operations.warehouse_wecom_report": "查看仓库企微报表", "operations.product_choices": "查询本次采购或仓库操作可用的产品",
    "operations.list_competitors": "查看运营项目对手信息", "operations.add_competitor": "登记运营项目对手信息",
    "operations.edit_competitor": "更新运营项目对手信息", "operations.list_project_users": "查看项目用户清单",
    "operations.add_project_user": "登记项目用户", "operations.edit_project_user": "更新项目用户资料",
    "operations.draft_school_visit": "整理学校跟进草稿",
    "technical_orders.engineer_monthly_orders": "查询工程师月度工单统计",
    "technical_orders.engineer_monthly_tasks": "查看工程师月度任务明细",
    "technical_orders.engineer_candidates": "查询可纳入统计的工程师", "technical_orders.add_engineer": "添加工程师到统计名单",
    "hikvision_monitor.dashboard": "查询海康视频离线巡检概览与区域告警",
    "hikvision_monitor.records": "查询海康视频巡检离线或未录制明细",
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
    "organizer.summary": "查询本人可见的跨模块历史关联、待核对和保留独立的数量",
    "vehicles.intake_summary": "查看历史审批自动建档、已关联和待人事核对数量",
    "vehicles.dashboard": "按起止日期和车辆汇总用车审批、费用、加油及保养年检保险提醒",
    "vehicles.create_vehicle": "建立公司车辆档案", "vehicles.update_vehicle": "更新或停启车辆档案及保养计划",
    "vehicles.vehicle_detail": "核对车辆责任人、里程和版本", "vehicles.event_detail": "核对车辆费用及加油明细",
    "vehicles.add_event": "登记加油、里程、维修、保养或其他车辆费用", "vehicles.update_event": "更正车辆明细",
    "vehicles.approval_detail": "查看原始车辆审批及归属", "vehicles.link_approval": "关联或重置车辆审批归属",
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
    "kb.organize": "整理知识文档，返回可修改草稿", "kb.create_entry": "新建部门知识文档",
    "kb.edit_entry": "编辑知识文档正文，需先读取版本", "kb.doc": "读取知识文档、当前版本和编辑权限",
    "kb.docs": "浏览部门知识文档", "kb.meta": "查询部门空间与默认归属", "kb.doc_chunks": "分段读取知识正文",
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
    if module == "vehicles": return "confirm"
    if module == "operations":
        return "query" if name in {"draft_feedback", "draft_proposal"} else "confirm"
    if module == "market" and name in {"create_key_project", "edit_key_project", "create_key_task", "edit_key_task", "key_task_feedback"}: return "confirm"
    if module == "imports" and name in {"wecom_search", "wecom_preview"}: return "query"
    if module == 'imports' and name in {'upload', 'analyze'}: return 'execute'
    if module in {"admin", "mcp_config", "contracts", "journal", "expenses", "finance_data", "imports", "receivables", "collections", "wecom_approval"}: return "confirm"
    if module == "market" and name == "pause_follow": return "confirm"
    if module == "wecom_console": return "query" if name == "test_credential" else "confirm"
    if module == "kb" and name == "organize": return "query"
    if module == "kb" and name in {"create_entry", "edit_entry", "update_doc", "review", "archive", "create_category", "update_category"}: return "confirm"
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
        if self.route:
            for dep in self.route.dependant.dependencies:
                grant = getattr(dep.call, "section_grant", None)
                if grant and not any(p.has_section(grant[0], key) for key in grant[1]):
                    return False
        if self.module == "receivables" and p.data_scope != "all": return False
        if any(not any(p.has_menu(menu) for menu in group) for group in self.groups): return False
        if any(not p.can(button) for button in self.buttons): return False
        if self.route and not _source_allowed(self.route.endpoint, p): return False
        if self.mcp_code:
            row = mcp_rows.get(self.mcp_code)
            from app.api.mcp_config import _can_call
            return row is not None and _can_call(p, row)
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
            if op_id in {"imports.wecom_confirm", "imports.upload"}:
                schema["body"]["properties"].pop("auto_import", None)
                schema["body"]["additionalProperties"] = False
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


@dataclass(frozen=True)
class OperationScope:
    project_count: int
    sections: frozenset[str]
    managed_sections: frozenset[str]
    execution_sections: frozenset[str]
    feedback_denial: str
    can_review: bool = False
    can_configure: bool = False
    can_propose: bool = False
    can_edit_competitors: bool = False


def operation_scope(db, p: Principal) -> OperationScope:
    """合并本人可见项目。先在同一项目内判断角色与分区，再合并可用操作。"""
    from app.core.permissions import OPERATIONS_FEEDBACK
    from app.services import operations_plans as plans, operations_scope as scope, operations_service as ops

    empty = frozenset()
    if not p.has_menu("operations"):
        return OperationScope(0, empty, empty, empty, "当前账号未开通运营项目")
    # 额外区分本项目的观察成员与跨项目只读人员，二者在 ops.role 中都是 viewer。
    sections, managed, execution = set(), set(), set()
    feedback = review = configure = propose = competitors = False
    projects = scope.visible_views(db, p)
    for _, access, membership in projects:
        keys = set(access["sections"])
        sections.update(keys)
        if access["managed"]:
            managed.update(keys)
            configure |= ops.can_manage_all(p) or p.has_section("operations", "settings")
        if access["managed"] or membership in ops.EXECUTION_ROLES:
            execution.update(keys)
        if "tasks" in keys:
            feedback |= access["managed"] or membership is not None
            review |= plans.company_reviewer(p) or membership in {"manager", "co_owner", "reviewer"}
        propose |= {"products", "outreach"} <= keys
        competitors |= "competitors" in keys and (
            ops.can_manage_all(p) or membership in ops.EXECUTION_ROLES)
    denial = ""
    if not p.can(OPERATIONS_FEEDBACK):
        denial = "当前账号未获「反馈运营任务」操作权限"
    elif not ops.can_manage_all(p) and not p.has_section("operations", "tasks"):
        denial = "当前账号未开通运营项目的「任务情况」分区"
    elif not projects:
        denial = "当前没有可见的运营项目，请联系项目负责人核对团队成员"
    elif "tasks" not in sections:
        denial = "可见项目未开通任务或未向你开放「任务情况」分区"
    elif not feedback:
        denial = "仅有跨项目查看权限，反馈需加入该项目团队"
    return OperationScope(len(projects), frozenset(sections), frozenset(managed), frozenset(execution), denial,
                          review, configure, propose, competitors)


# 原接口在服务层按项目和分区校验，不能仅靠路由 Depends 或角色名称推断。
_VIEW_SECTIONS = {
    "tasks": ("monthly_plan", "operation_tasks", "operation_task"),
    "income": ("operations_performance_income", "daily_receipts", "income_board"),
    "outreach": ("school_history", "visits", "outreach_goals"),
    "reports": ("operation_digest", "saved_digests", "generate_digest", "saved_digest", "digest_settings"),
    "user_list": ("list_project_users",), "products": ("product_library",), "warehouse": ("warehouse_wecom_report",),
    "competitors": ("list_competitors",), "progress": ("project_progress_history",), "funds": ("project_funds",),
}
_MANAGE_SECTIONS = {
    "team": ("save_operation_member", "add_project_members", "member_visibility", "save_member_visibility"),
    "settings": ("project_controls", "save_project_controls"),
    "progress": ("record_project_progress", "record_project_progress_entries"),
    "user_list": ("add_project_user", "edit_project_user"),
    "products": ("create_product", "edit_product"), "reports": ("save_digest_settings",),
    "income": ("preview_income_feed", "add_school_income", "edit_school_income"),
    "procurement": ("add_school_equipment", "edit_school_equipment"),
    "outreach": ("save_outreach_goal", "transition_school"),
}
_EXECUTE_SECTIONS = {
    "tasks": ("edit_operation_task", "discuss_task", "submit_operation_delay_reason"),
    "outreach": ("add_visit", "draft_school_visit"),
}


def _choices(op, part, field_name, options, *, page=None):
    """只收窄当前请求的参数，不修改进程共享的 OpenAPI 模板。"""
    props = op.schema[part]["properties"]
    original = props[field_name]
    choices = [key for key in options if "enum" not in original or key in original["enum"]]
    if not choices:
        return None
    field_schema = {**original, "enum": choices}
    schema = {**op.schema[part], "properties": {**props, field_name: field_schema}}
    if "default" in original and original["default"] not in choices:
        if op.method == "GET" and len(choices) == 1:
            field_schema["default"] = choices[0]
        else:
            # 不为写操作或多选范围默默改变默认目标。
            field_schema.pop("default")
            schema["required"] = sorted({*schema.get("required", []), field_name})
    return replace(op, page=page or op.page, schema={**op.schema, part: schema})


def _operation_entry(op, p, scope):
    from app.services import operations_plans as plans, operations_scope, operations_service as ops
    from app.schemas.operations_assets import MaintenanceKind
    from typing import get_args

    name = op.route.name
    if name == "create_operation":
        return op if ops.can_create(p) else None
    if name in {"options", "list_operations"}:
        return op
    if not scope.project_count:
        return None
    for rules, sections in ((_VIEW_SECTIONS, scope.sections), (_MANAGE_SECTIONS, scope.managed_sections),
                            (_EXECUTE_SECTIONS, scope.execution_sections)):
        for section, actions in rules.items():
            if name in actions:
                return op if section in sections else None
    if name in {"draft_feedback", "operation_feedback"}:
        return None if scope.feedback_denial else op
    if name == "create_operation_task":
        if "tasks" not in scope.execution_sections:
            return None
        return op if "tasks" in scope.managed_sections else _choices(op, "body", "source", ["self"])
    if name == "review_operation_task":
        return op if scope.can_review else None
    if name == "review_operation_delay":
        return op if "tasks" in scope.sections and plans.company_reviewer(p) else None
    if name == "edit_operation":
        return op if scope.can_configure else None
    if name in {"create_school", "edit_school", "save_school_region"}:
        return op if scope.managed_sections & operations_scope.SCHOOL_FEATURES else None
    if name == "draft_proposal":
        return op if scope.can_propose else None
    if name in {"add_competitor", "edit_competitor"}:
        return op if scope.can_edit_competitors else None
    if name == "product_choices":
        return _choices(op, "query", "section", sorted(scope.managed_sections))
    if name == "warehouse":
        return _choices(op, "query", "scrap", [key == "scrap" for key in ("warehouse", "scrap") if key in scope.sections])
    if name == "stock_movement":
        actions = op.schema["body"]["properties"]["action"]["enum"]
        return _choices(op, "body", "action", [k for k in actions if (
            "scrap" if k.startswith("scrap_") else "warehouse") in scope.managed_sections])
    if name in {"maintenance_records", "maintenance_history", "create_maintenance", "update_maintenance"}:
        allowed = {"create_maintenance": scope.managed_sections,
                   "update_maintenance": scope.execution_sections}.get(name, scope.sections)
        kinds = [k for k in get_args(MaintenanceKind) if k in allowed]
        if name == "maintenance_history":
            return op if kinds else None
        return _choices(op, "query" if name == "maintenance_records" else "body", "kind", kinds)
    return op


# 小聚同时校验 MCP 注册授权与原业务权限。个人审批始终只查本人。
_MCP_ENDPOINTS = {
    "fin.daily_expense_report": "reports.generate", "fin.project_profit": "reports.generate",
    "fin.bank_flow_sync": "flows.import_flow", "crm.contract_register": "contracts.create",
    "board.executive_daily": "board.morning", "board.compare": "board.compare",
    "kb.search": "kb.search", "kb.bid_check": "tender.bid_check", "hr.attendance_summary": "hr.summary",
    "proj.milestone_update": "projects.milestone_action", "cs.ticket_register": "service.register",
    "market.weekly_report": "market.generate_report", "ops.project_status": "operations.list_operations",
    "ops.task_create": "operations.create_operation_task", "ops.task_feedback": "operations.operation_feedback",
    "ops.task_review": "operations.review_operation_task",
}


class _AccountCatalog:
    """一次请求内复用授权查询。原业务路由仍逐次校验目标记录与操作权限。"""

    def __init__(self, p, db):
        self.p, self.db = p, db

    @cached_property
    def pages(self):
        from app.services.xiaoju_access import pages
        return {item["key"]: item["path"] for item in pages(self.db, self.p)}

    @cached_property
    def operations_access(self):
        return operation_scope(self.db, self.p)

    @cached_property
    def mcp_rows(self):
        return {row.tool_code: row for row in self.db.scalars(select(McpTool))}

    @cached_property
    def source(self):
        # 只加载授权与来源配置，不反序列化整本工作簿。
        from app.services.operations_performance import _fixed_source
        return _fixed_source(self.db)

    @cached_property
    def contract_sources(self):
        from app.models import ContractWorkbook
        from app.services import contract_workbook_sync as sync
        fixed = sync._restricted_business_source(self.db, self.p)
        rows = select(ContractWorkbook.source_key, ContractWorkbook.config).where(sync.contract_sources())
        return {key: self.p.id == config.get("reader_id") and self.p.can("contracts:write")
                for key, config in self.db.execute(rows) if key != fixed and sync.can_view(self.p, config)}

    @cached_property
    def workbook_views(self):
        from app.services import business_workbook as wb
        return {view: self.pages[menus[0]] for view, menus in wb.MENUS.items()
                if menus[0] in self.pages and (self.source is None or wb.can_access_view(self.p, self.source.config, view))}

    def _workbook(self, op):
        from app.services import collection_service, collection_receipt_review, operations_performance
        from app.services.business_record_access import unrestricted

        p, views = self.p, self.workbook_views
        if op.id == "business_workbook.operations_performance_view":
            return op
        if op.id == "business_workbook.sync_operations_performance":
            return op if operations_performance._can_sync(self.source, p) else None
        if op.id == "business_workbook.synchronize":
            if not (self.source and unrestricted(p) and p.id == self.source.config.get("reader_id") and p.can("contracts:write")):
                return None
        if op.id == "business_workbook.save_collection_reminder" and not collection_service.can_request(p):
            return None
        if op.id == "business_workbook.save_collection_receipt_review" and not collection_receipt_review.can_manage(p):
            return None
        if op.id == "business_workbook.record_project_feedback":
            views = {k: v for k, v in views.items() if (k == "opportunities" and p.can("opp:write")) or
                     (k == "tender" and (p.can("feedback:write") or p.can("milestone:write")))}
        for part in ("path", "query"):
            view = op.schema[part]["properties"].get("view")
            if view:
                permitted = [key for key in view["enum"] if key in views]
                return _choices(op, part, "view", permitted, page=views[permitted[0]]) if permitted else None
        key = "collections" if op.id == "business_workbook.collection_followup" else op.path.removeprefix(
            "/api/v1/business-workbook/").split("/", 1)[0]
        return replace(op, page=views[key]) if key in views else None

    @cached_property
    def non_key_team(self):
        # 历史项目不在当前项目列表，仍需保留本人参与任务的直达权限。
        from app.models import BizProject
        from app.services.key_projects import membership_scope
        return self.db.scalar(select(BizProject.id).where(BizProject.is_deleted.is_(False),
            membership_scope(self.p, is_key=False)).limit(1)) is not None

    def _project(self, op):
        from app.api.projects import LIST_MENUS
        from app.services import key_projects as keys

        p, pages = self.p, self.pages
        if op.id in {"projects.list_projects", "projects.detail"}:
            scopes = op.schema["query"]["properties"]["scope"]["enum"]
            choices = {s: pages[k] for s, k in LIST_MENUS.items() if s in scopes and k in pages
                       and (p.has_menu(k) or s == "all" and op.id == "projects.list_projects")}
            return _choices(op, "query", "scope", choices, page=next(iter(choices.values()), None))
        if op.id in {"projects.project_tasks", "projects.project_task_detail", "projects.project_task_feedback",
                     "projects.project_task_options", "projects.create_project_task", "projects.update_project_task"}:
            page = pages.get("projects") or pages.get("general_projects")
            if not (page or self.non_key_team):
                return None
            return replace(op, page=page or pages.get("history_projects", "/"))
        if op.id in {"market.key_task_detail", "market.key_task_feedback", "market.create_key_task", "market.edit_key_task",
                     "market.key_monthly_tasks"}:
            page = pages.get("market") or (pages.get("projects") if p.has_menu("projects") else None)
            return replace(op, page=page) if page else None
        if "scope" not in op.schema["query"]["properties"] or op.module != "market":
            return op
        if op.id == "market.pause_follow" and not keys.can_pause(p):
            return None
        choices = {}
        for s, key in (("key", "market"), ("general", "general_projects")):
            if op.id == "market.create_key_project" and not keys.can_create(p, is_key=s == "key"):
                continue
            if p.has_menu(key) or (op.id in {"market.board", "market.key_project_detail"} and key in pages):
                choices[s] = pages[key]
            elif op.id in {"market.key_project_detail", "market.edit_key_project", "market.key_project_options",
                           "market.add_key_project_team", "market.pause_follow"} and p.has_menu("projects"):
                choices[s] = pages["projects"]
            elif op.id == "market.key_project_detail" and s == "general" and self.non_key_team:
                choices[s] = pages.get("projects", "/")
        return _choices(op, "query", "scope", choices, page=next(iter(choices.values()), None))

    def _mcp(self, op):
        if op.mcp_code == "oa.pending_approvals":
            return op
        endpoint = _MCP_ENDPOINTS.get(op.mcp_code)
        direct = self.entry(operations()[endpoint]) if endpoint else None
        if not direct:
            return None
        if op.mcp_code == "market.weekly_report" and not self.p.has_menu("market"):
            return None
        if op.mcp_code in {"fin.daily_expense_report", "fin.project_profit"}:
            kind = "daily_expense" if op.mcp_code == "fin.daily_expense_report" else "weekly_profit"
            if kind not in direct.schema["body"]["properties"]["report_type"].get("enum", ()):
                return None
        if op.mcp_code == "ops.task_create":
            return _choices(op, "body", "source", direct.schema["body"]["properties"]["source"].get("enum", ()),
                            page=direct.page)
        return replace(op, page=direct.page)

    def entry(self, op):
        from app.services import collection_service, import_service, kb_service, report_service
        p = self.p
        if not op.allowed(p, self.mcp_rows if op.mcp_code else {}):
            return None
        if op.mcp_code:
            return self._mcp(op)
        if op.module in {"hr", "vehicles"}:
            # 复用接口 Depends，避免小聚目录与实际可执行分区不一致。
            for dep in op.route.dependant.dependencies:
                if not inspect.isfunction(dep.call):
                    continue
                guards = inspect.getclosurevars(dep.call).nonlocals
                if "section" in guards and not p.has_section("hr", guards["section"]):
                    return None
                if guards.get("company") and p.data_scope != "all":
                    return None
                if dep.call.__name__ == "_personal" and p.sections and "hr" in p.sections and "qa" not in p.sections["hr"]:
                    return None
        if op.module == "operations":
            if not self.operations_access.project_count and "operations" not in self.pages:
                return None
            return _operation_entry(op, p, self.operations_access)
        if op.module == "business_workbook":
            return self._workbook(op)
        if op.module in {"market", "projects"}:
            return self._project(op)
        if op.module in {"board", "performance"} and op.module not in self.workbook_views:
            return None
        if op.id in {"contracts.workbook_detail", "contracts.workbook_rows", "contracts.workbook_export",
                     "contracts.sync_workbook", "contracts.link_workbook_row"}:
            write = op.id in {"contracts.sync_workbook", "contracts.link_workbook_row"}
            return _choices(op, "path", "key", [key for key, can_run in self.contract_sources.items() if not write or can_run])
        if op.id == "contracts.signing" and "contracts" not in self.workbook_views:
            return None
        if op.id in {"collections.sporadic_options", "collections.create_sporadic_project", "collections.edit_sporadic_project"}:
            return op if collection_service.can_request(p) else None
        if op.id == "reports.generate":
            return _choices(op, "body", "report_type", [k for k in report_service.REPORT_TYPES if report_service.allowed(p, k)])
        if op.module == "technical_orders" and op.id != "technical_orders.monthly_orders":
            from app.services import technical_engineer_orders as engineers
            if not (engineers.can_view_team(p) or p.can("technical_orders:department")):
                return None
            if op.id in {"technical_orders.engineer_candidates", "technical_orders.add_engineer"}:
                return op if engineers._can_manage_roster(self.db, p) else None
        if op.module == "hikvision_monitor":
            from app.models import HikvisionParticipant
            from app.services import hikvision_monitor as hm
            from app.services.technical_orders import can_view_team
            if not (hm.can_manage(self.db, p) or can_view_team(p) or p.can("technical_orders:department")
                    or self.db.get(HikvisionParticipant, p.id) is not None):
                return None
            return op
        if op.module == "wecom_approval":
            from app.api.wecom_approval import MENU_OF
            if op.id in {"wecom_approval.submit", "wecom_approval.template"}:
                kinds = {k: self.pages[menu] for k, menu in MENU_OF.items() if p.has_menu(menu)}
                return _choices(op, "body" if op.method == "POST" else "path", "kind", kinds, page=next(iter(kinds.values()), None))
            if op.id in {"wecom_approval.records", "wecom_approval.record_detail"}:
                return replace(op, page="/approvals")
            if op.id == "wecom_approval.put_config":
                return replace(op, page="/admin")
        if op.id in {"wecom_sync.records", "wecom_sync.related"}:
            from app.services import wecom_sync_catalog as sync
            return _choices(op, "path", "module", [k for k, spec in sync.MODULES.items() if any(p.has_menu(m) for m in spec.menus)])
        if op.module in {"kb", "imports", "mcp_config"} and not p.has_menu("mcp" if op.module == "mcp_config" else op.module):
            return None
        if op.id in {"kb.create_category", "kb.update_category"}:
            return op if kb_service._is_manager(p) else None
        if op.id == "kb.review" and not kb_service._is_manager(p):
            from app.models import KbCategory
            roles = {name: codes for name, _, codes, _ in kb_service.DEFAULT_TREE}
            roles.update(self.db.execute(select(KbCategory.name, KbCategory.reviewer_roles).where(KbCategory.parent_id.is_(None))).all())
            return op if any(set(p.role_codes).intersection(codes or []) for codes in roles.values()) else None
        if op.id == "imports.batches" and not import_service.is_handler(p):
            return _choices(op, "query", "scope", ["mine"])
        if op.id == "imports.dismiss":
            return op if import_service.is_handler(p) else None
        if op.id == "imports.to_clean":
            return op if import_service.can_clean(p) else None
        return op


CATALOG_CACHE_TTL_SECONDS = 60.0
CATALOG_CACHE_MAXSIZE = 256
_catalog_cache_lock = threading.RLock()
_catalog_cache: OrderedDict[tuple[int, str], tuple[float, dict[str, Operation]]] = OrderedDict()
_catalog_stats = {"hits": 0, "misses": 0}


def permission_revision(db, p: Principal) -> str:
    """生成当前账号权限与可见业务配置摘要，任意权限变动立即改变版本号并使目录缓存失效。"""
    from app.models import ContractWorkbook, HikvisionParticipant, KbCategory
    from app.services.permission_revision import grant_revision

    grants = grant_revision(db, p)
    sections = {k: sorted(v) for k, v in sorted((p.sections or {}).items())} if p.sections is not None else None
    workbook_sig = None
    if p.menus & {"board", "contracts", "collections", "opportunities", "tender_projects", "performance", "operations"}:
        rows = db.execute(select(ContractWorkbook.source_key, ContractWorkbook.config).order_by(ContractWorkbook.source_key)).all()
        workbook_sig = [(k, cfg) for k, cfg in rows]
    kb_sig = None
    if p.has_menu("kb"):
        rows = db.execute(select(KbCategory.name, KbCategory.reviewer_roles).where(KbCategory.parent_id.is_(None)).order_by(KbCategory.name)).all()
        kb_sig = [(name, sorted(codes or [])) for name, codes in rows]
    hik_member = bool(p.has_section("technical_orders", "hikvision") and db.get(HikvisionParticipant, p.id) is not None)
    payload = {
        "grants": grants,
        "menus": sorted(p.menus),
        "buttons": sorted(p.buttons),
        "scope": p.data_scope,
        "sections": sections,
        "all_projects": p.can_view_all_projects,
        "admin": p.is_admin,
        "sys_mgr": p.is_system_manager,
        "status": p.user.status,
        "workbench": p.workbench_enabled,
        "hik": hik_member,
        "wb": workbook_sig,
        "kb": kb_sig,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def invalidate_catalog_cache(user_id: int | None = None) -> None:
    """清理指定账号或全量业务目录缓存。"""
    with _catalog_cache_lock:
        if user_id is None:
            _catalog_cache.clear()
        else:
            stale = [key for key in _catalog_cache if key[0] == int(user_id)]
            for key in stale:
                _catalog_cache.pop(key, None)


def catalog_cache_stats() -> dict:
    """返回目录缓存命中统计，供监控与测试校验。"""
    with _catalog_cache_lock:
        return {
            "hits": _catalog_stats["hits"],
            "misses": _catalog_stats["misses"],
            "size": len(_catalog_cache),
            "ttl_seconds": CATALOG_CACHE_TTL_SECONDS,
            "maxsize": CATALOG_CACHE_MAXSIZE,
        }


def available(p, db):
    from app.services.xiaoju_access import can_access
    if not can_access(p):
        return {}
    revision = permission_revision(db, p)
    cache_key = (int(p.id), revision)
    now = time.monotonic()
    static_ops = None
    with _catalog_cache_lock:
        cached = _catalog_cache.get(cache_key)
        if cached is not None:
            ts, ops = cached
            if now - ts < CATALOG_CACHE_TTL_SECONDS:
                _catalog_cache.move_to_end(cache_key)
                _catalog_stats["hits"] += 1
                static_ops = dict(ops)
            else:
                _catalog_cache.pop(cache_key, None)
    if static_ops is None:
        access = _AccountCatalog(p, db)
        static_ops = {key: item for key, op in operations().items() if (item := access.entry(op))}
        with _catalog_cache_lock:
            _catalog_stats["misses"] += 1
            # 同一账号权限版本变化时，清理该账号旧版本缓存条目。
            for old_key in [k for k in _catalog_cache if k[0] == int(p.id) and k != cache_key]:
                _catalog_cache.pop(old_key, None)
            _catalog_cache[cache_key] = (now, dict(static_ops))
            _catalog_cache.move_to_end(cache_key)
            while len(_catalog_cache) > CATALOG_CACHE_MAXSIZE:
                _catalog_cache.popitem(last=False)
    from app.services import wecom_cli_service
    result = dict(static_ops)
    result.update(wecom_cli_service.operations(p.id))
    return result


def get(operation_id, p, db):
    from app.services.xiaoju_access import require_access
    require_access(p)
    op = operations().get(operation_id)
    if op is None:
        from app.services import wecom_cli_service
        op = wecom_cli_service.operations(p.id).get(operation_id)
        if not op:
            raise not_found("业务功能")
        return op
    # 优先复用按 (user_id, permission_revision) 校验的目录缓存，消除每次 describe/execute 的重复 DB 查询。
    cached_ops = available(p, db)
    hit = cached_ops.get(operation_id)
    if hit is not None:
        return hit
    access = _AccountCatalog(p, db)
    item = access.entry(op)
    if not item:
        if operation_id in {"operations.operation_feedback", "operations.draft_feedback", "mcp.ops.task_feedback"}:
            if access.operations_access.feedback_denial:
                raise forbidden(access.operations_access.feedback_denial)
        if operation_id in {"operations.record_project_progress", "operations.record_project_progress_entries"}:
            raise forbidden("只有具备项目进度权限的项目负责人或项目管理员可登记进度")
        if operation_id in {"operations.review_operation_task", "mcp.ops.task_review", "operations.review_operation_delay"}:
            raise forbidden("当前账号不能执行此审核，请核对项目组与审核权限")
        raise forbidden("当前账号无权执行该业务功能")
    return item
