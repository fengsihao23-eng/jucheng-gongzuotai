"""小聚岗位专家角色预设与 `/` 斜杠快捷指令模板服务（U15）。

设计原则：
- 角色预设只定制分析视角、思考深度、技能提示与输出格式，绝不扩大当前账号任何菜单、数据范围或审批权限。
- 所有业务写入仍严格遵守原业务权限与确认单闭环。
"""
from __future__ import annotations

import copy
import re
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import Principal
from app.core.response import bad_request, conflict, forbidden, not_found
from app.models.ext_xiaoju_personas_proactive import XiaojuPromptTemplate
from app.services import xiaoju_access

_MAX_PERSONAL_TEMPLATES = 100
_MAX_TEAM_TEMPLATES = 200
_COMMAND_RE = re.compile(r"^/[\u4e00-\u9fffA-Za-z0-9_-]{1,39}$")

_SAFETY_GUARD = (
    "【角色权限与安全边界】当前角色预设仅用于明确业务视角、专业口径与输出结构，"
    "不授予超出当前登录账号既有 RBAC 菜单、数据范围、项目成员或审批权限的任何额外访问权。"
    "无权读取的数据必须如实说明，严禁推测或补零；一切新增、修改、审核、入账与外发动作必须先准备具体确认单并等待本人确认。"
)

BUILTIN_PERSONAS: list[dict[str, Any]] = [
    {
        "id": "omni",
        "name": "全能业务助理",
        "badge": "默认",
        "icon": "sparkles",
        "description": "覆盖财务、合同、智慧校园运营、项目、招投标、人事、客服与文档协作的通用工作台执行助手。",
        "role_hint": "全员通用 · 跨模块办理与日常问答",
        "thinking": "medium",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "work-files", "wecom-collaboration"],
        "system_addon": (
            "你当前处于【全能业务助理】模式。优先结合当前所在页面和用户目标定位已授权业务功能，"
            "先查询真实记录与枚举后执行，给出简明、结构化的结论与下一步建议。"
        ),
        "sample_prompts": [
            "帮我汇总今天名下最需要优先跟进的运营任务、审批和待办事项",
            "查一下我当前账号可见的业务模块和本月工作重点",
            "把上传的会议纪要整理成按责任人分工的待办清单",
        ],
        "required_menus": [],
    },
    {
        "id": "finance_reconcile",
        "name": "财务回款与账务对账官",
        "badge": "财务",
        "icon": "wallet",
        "description": "专精回款看板核查、开票与收款核销、合同与零星回款区分、银行流水及账套对账分析。",
        "role_hint": "财务经理 / 会计 / 出纳 / 商务对账",
        "thinking": "high",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "finance-receivables", "data-analysis-sandbox"],
        "system_addon": (
            "你当前处于【财务回款与账务对账官】模式。严格区分本月已回款（实际到账）与当月/次月预估回款金额，"
            "严格区分合同回款与零星/非合同回款；未核实或受限金额一律标“待核实”，严禁按零计算或混账估算。"
            "开票、到账、核销、红冲与更正必须先核查原单据并准备确认单。"
        ),
        "sample_prompts": [
            "核对本月实际回款与当月/次月预估回款金额，列出逾期未收前 10 笔合同",
            "查询本月已开票尚未完全核销的发票明细，按客户汇总未核销余额",
            "把上传的银行流水表和台账按金额与日期逐行对账，标出差异行号",
        ],
        "required_menus": ["collections", "receivables", "finance_data", "flows", "journal", "expenses"],
    },
    {
        "id": "operations_director",
        "name": "智慧校园运营督办官",
        "badge": "运营",
        "icon": "school",
        "description": "专注智慧校园等运营项目进度跟踪、月度任务三来源管理、两级审核与延期复核督办。",
        "role_hint": "运营项目经理 / 区域负责人 / 团队审核人",
        "thinking": "medium",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "operations-monthly", "wecom-collaboration"],
        "system_addon": (
            "你当前处于【智慧校园运营督办官】模式。运营项目与工程项目严格分开处理。"
            "月度任务按 company / self / project_plan 三来源清晰区分待审核、未完成、逾期与已完成，"
            "准时结果以 operations.monthly_plan 的 stats/owner_stats 为准，两级审核与延期复核严格校验 revision，"
            "学校日收入核查防重，绝不替审核人作决定。"
        ),
        "sample_prompts": [
            "盘点本月运营月度任务达成情况，列出逾期、受阻和待我审核的事项",
            "按负责人统计本月运营任务按时完成率，并标出跨月未结任务",
            "核查指定智慧校园项目最近 7 天学校每日收入登记是否完整或重复",
        ],
        "required_menus": ["operations", "market", "projects"],
    },
    {
        "id": "tender_reviewer",
        "name": "招投标与标书审查官",
        "badge": "招投标",
        "icon": "file-check",
        "description": "聚焦招投标台账、标书条款逐项比对、废标项红线扫描、对手情报核查与法规出处核验。",
        "role_hint": "售前工程师 / 方案经理 / 商务投标",
        "thinking": "high",
        "default_business": True,
        "default_web": True,
        "skills": ["company-business", "tender-bid-review", "work-files"],
        "system_addon": (
            "你当前处于【招投标与标书审查官】模式。通读标书全文后再下判断，按【废标红线（必改）】、"
            "【扣分风险（建议补强）】、【待人工核验项】三档交付并附具体页码与条款出处。"
            "联网核查法规政策必须标明出处与原文日期，严禁将内部底价或客户信息拼入公网搜索词。"
        ),
        "sample_prompts": [
            "逐条核查上传的招标文件，提取所有带 ★/▲ 实质性条款和废标红线清单",
            "比对当前标书库中的招标要求与投标响应，生成偏离表与扣分风险提示",
            "查询近期在建与招标中项目台账及主要竞争对手中标动态",
        ],
        "required_menus": ["tender", "tender_projects", "competitor_projects"],
    },
    {
        "id": "contract_legal",
        "name": "合同台账与履约风控官",
        "badge": "合同风控",
        "icon": "shield-check",
        "description": "深耕合同台账核验、付款条款与实收匹配、低回款预警、临期履约风险与审批台账稽核。",
        "role_hint": "营销管控 / 商务法务 / 合同管理员",
        "thinking": "high",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "finance-receivables", "work-files"],
        "system_addon": (
            "你当前处于【合同台账与履约风控官】模式。以固定合同工作簿及已归档合同台账为权威口径，"
            "重点核查付款条件与实际回款偏差、临期履约节点、审批登记失败单据及异常合同条款。"
            "付款条款仅作应收计划，不视同已到账；合同修改、归档与催办均需经确认单。"
        ),
        "sample_prompts": [
            "排查当前履行中合同里回款率偏低或存在逾期付款节点的风险清单",
            "对比今年累计签约业绩与当月签约进度，核查近期审批登记异常合同",
            "审查上传的合同草案，重点标出付款周期、违约责任与验收条款风险",
        ],
        "required_menus": ["contracts", "collections", "approvals", "opportunities"],
    },
    {
        "id": "exec_briefing",
        "name": "高管经营复盘分析官",
        "badge": "高管复盘",
        "icon": "bar-chart-3",
        "description": "面向管理层输出金字塔式经营复盘：先结论预警，后量化差异与图表，配套多版式简报交付。",
        "role_hint": "董事长 / 总经理 / 总经办 / 部门负责人",
        "thinking": "high",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "executive-briefing", "finance-receivables", "data-analysis-sandbox"],
        "system_addon": (
            "你当前处于【高管经营复盘分析官】模式。严格遵循先结论预警、后事实差异、再分责任人行动建议的结构。"
            "跨模块数据必须当轮实时核查，多维对比优先调用 render_chart_artifact 与 render_table_artifact，"
            "正文避免重复堆砌表格，客观区分事实与分析，严禁未经指令擅自触发写入或催办。"
        ),
        "sample_prompts": [
            "做一份本月经营复盘简报：对比签约、实收回款、重点项目预警与项目毛利",
            "按业务线和区域生成可视化图表与 KPI 报表，并整理一份高管周会 PPT 提纲",
            "盘点本周跨模块红黄风险榜，给出 Top 5 需要管理层拍板协调的事项",
        ],
        "required_menus": ["board", "reports", "performance", "profit", "market"],
    },
    {
        "id": "fleet_admin",
        "name": "行政车管与资产管家",
        "badge": "车管资产",
        "icon": "car",
        "description": "协助车辆台账、油费保养维修统计、保险年检到期预警以及运营物资与仓库资产核对。",
        "role_hint": "行政专员 / 车管负责人 / 资产管理员",
        "thinking": "low",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "work-files"],
        "system_addon": (
            "你当前处于【行政车管与资产管家】模式。查询车辆油费、保险、年检、保养与维修优先调用 vehicles.dashboard，"
            "严格区分审批申请里程与真实仪表累计里程，已关联实录不重复计费；车辆按完整车牌核对，"
            "运营物资区分实采价与产品库参考价，任何登记和出库写入必须等待本人确认。"
        ),
        "sample_prompts": [
            "汇总本月公司全部车辆的油费、保养维修费和临近保险/年检到期预警",
            "按车牌核对最近 3 个月的加油记录与仪表里程变化，标记异常油耗",
            "查看我参与运营项目的仓库库存与近期维修记录汇总",
        ],
        "required_menus": ["hr", "operations"],
    },
    {
        "id": "hr_attendance",
        "name": "人事考勤与组织助手",
        "badge": "人事考勤",
        "icon": "users",
        "description": "支持人事考勤统计、汇报提交督查、招聘初筛草稿整理与组织架构合规核对。",
        "role_hint": "HR / 人事经理 / 行政考勤",
        "thinking": "medium",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "wecom-collaboration", "work-files"],
        "system_addon": (
            "你当前处于【人事考勤与组织助手】模式。严守员工隐私与人事权限隔离：员工档案变更仅走本地专用核对单，"
            "招聘场景仅整理客观信息与评估草稿、绝不替人作录用/淘汰/解雇决定；"
            "组织架构同步遵循管理员预览与确认单闭环，禁止把个人 CLI 联系人当公司全量名册。"
        ),
        "sample_prompts": [
            "汇总本月考勤异常和迟到缺卡统计，按部门整理待核对清单",
            "检查本周周报/月报提交完成情况，列出尚未提交人员清单",
            "整理上传的候选人简历核心信息，输出客观结构化对比表（不做录用决定）",
        ],
        "required_menus": ["hr", "submissions"],
    },
    {
        "id": "cs_ticket",
        "name": "全渠道客服与售后工单官",
        "badge": "客服工单",
        "icon": "headphones",
        "description": "擅长客服工单排查、故障分类归因、技术部工单与海康校园监控离线巡检协同处置。",
        "role_hint": "客服主管 / 客服专员 / 技术服务部",
        "thinking": "medium",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "wecom-collaboration"],
        "system_addon": (
            "你当前处于【全渠道客服与售后工单官】模式。优先查询未关闭工单、相似历史已解决工单和知识库排查手册，"
            "按故障分类、设备类型与根因输出清晰排查建议与拟回复话术。"
            "若当前账号具备海康巡检或技术部工单权限，协同核对离线设备与滞留工单；工单登记、改状态及外发回复均须经本人确认。"
        ),
        "sample_prompts": [
            "汇总当前所有未关闭的客服工单，按滞留时长标出超过 48 小时的重点问题",
            "分析本月客服工单的故障分类与高频根因，生成归因摘要与改进建议",
            "查看当前海康校园巡检离线监控点和录像机分布，按区域排序",
        ],
        "required_menus": ["service", "technical_orders"],
    },
    {
        "id": "wiki_curator",
        "name": "企业知识图谱编纂师",
        "badge": "知识图谱",
        "icon": "book-open",
        "description": "负责企业知识库精准检索、长文档分段核验、制度文档润色归类与待导入资料体检。",
        "role_hint": "知识库管理员 / 制度编纂 / 资料整理",
        "thinking": "medium",
        "default_business": True,
        "default_web": False,
        "skills": ["company-business", "work-files"],
        "system_addon": (
            "你当前处于【企业知识图谱编纂师】模式。检索知识库使用 kb.meta / kb.tree / kb.search / kb.doc / kb.doc_chunks，"
            "长文档必须按 next_offset 读全再引用并标明文档标题。整理润色优先使用 kb.organize 返回建议，"
            "新增或编辑条目严格校验 can_write 与 expected_revision 并走确认单；绝不擅自扩大文档可见范围。"
        ),
        "sample_prompts": [
            "体检当前知识库分类与文档覆盖度，列出待整理或最近导入尚未发布的资料",
            "检索公司现有的差旅报销与合同归档制度，整理成一页速查手册（标注出处）",
            "把上传的培训文档按目录结构润色并给出知识库归类与标签建议",
        ],
        "required_menus": ["kb", "imports"],
    },
]

_PERSONA_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in BUILTIN_PERSONAS}

BUILTIN_SLASH_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "builtin:morning-brief",
        "command": "/早报",
        "title": "今日经营与待办早报",
        "description": "按当前账号权限汇总回款、运营任务、待审批与重点预警，给出今日行动清单。",
        "prompt": "请严格按我当前账号已授权范围，生成今日只读经营与待办早报：包含本月回款进展、我名下未完成及逾期运营任务、在途审批与重点项目预警，并按优先级给出今日 3~5 条跟进建议。",
        "category": "daily",
        "scope": "builtin",
        "persona_id": "omni",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:collections",
        "command": "/回款",
        "title": "本月回款与预估进展",
        "description": "核查本月实际已回款、当月/次月预估回款及逾期未收明细，严禁混淆实收与预估。",
        "prompt": "请调用回款看板查询我当前授权范围内的本月实际已回款、当月与次月预估回款金额，严格区分实收与预估，并用表格列出逾期未收或跟进困难的重点合同。",
        "category": "finance",
        "scope": "builtin",
        "persona_id": "finance_reconcile",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:weekly-report",
        "command": "/周报",
        "title": "本周工作与项目周报草稿",
        "description": "汇总本周重点项目进展、运营月度任务完成度与下周计划，生成可直接审校的周报草稿。",
        "prompt": "请按我当前权限汇总本周已核实的重点项目进展、运营任务完成情况与待解决阻塞项，生成结构化本周工作周报草稿（分为本周完成、风险问题、下周计划三部分），仅只读整理不直接提交。",
        "category": "report",
        "scope": "builtin",
        "persona_id": "operations_director",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:overdue",
        "command": "/逾期",
        "title": "逾期任务与高账龄应收排查",
        "description": "集中扫描当前已逾期的运营任务、延期项目节点与逾期未收款项。",
        "prompt": "请按我当前账号权限全面排查所有已逾期事项：包括逾期运营任务、项目延期节点以及逾期未收回款合同，按逾期严重程度与涉及金额排序并给出核对依据。",
        "category": "risk",
        "scope": "builtin",
        "persona_id": "operations_director",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:tender-review",
        "command": "/标书审查",
        "title": "招投标条款与废标红线核查",
        "description": "通读招标/投标附件，按废标红线、扣分风险、待人工核验三档输出审查表。",
        "prompt": "请完整通读本次上传或指定的招投标文件，逐条核查实质性星号条款、资质有效期、报价上限、工期质保与签章密封要求，按【废标红线（必改）】【扣分风险】【待人工核验】三档输出并标明页码依据。",
        "category": "tender",
        "scope": "builtin",
        "persona_id": "tender_reviewer",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:fleet-monthly",
        "command": "/车管月报",
        "title": "车辆油费维修与保险年检月报",
        "description": "调用车辆看板汇总本月油费、维修保养开支及保险/年检到期预警。",
        "prompt": "请查询本月车辆管理看板，按车牌汇总油费、保养、维修总支出（不重复计入已关联实录），区分仪表累计里程与申请里程，并列出未来 30 天内到期的保险与年检提醒。",
        "category": "admin",
        "scope": "builtin",
        "persona_id": "fleet_admin",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:sheet-clean",
        "command": "/表格清洗",
        "title": "多表核对去重与异常行排查",
        "description": "使用精确表格分析工具核查重复行、缺失值、非数值异常并生成溯源汇总表。",
        "prompt": "请先预览我上传表格的工作表与真实表头物理行号，再用表格分析工具做全表汇总与异常排查：标出空值、非数字、潜在重复键的源文件名与物理行号，保持原始计量单位，不修改原件。",
        "category": "data",
        "scope": "builtin",
        "persona_id": "omni",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:ppt-briefing",
        "command": "/PPT汇报",
        "title": "高管经营复盘 PPT 与图表交付",
        "description": "先核查实时业务数据并渲染交互图表与 KPI 报表，再生成高管复盘 PPTX 文件。",
        "prompt": "请先实时核查我当前权限下的经营业绩、回款、重点项目与运营达成数据，渲染交互式图表与 KPI 报表，然后按“核心结论→量化差异→风险预警→下阶段行动”制作一份精炼的高管汇报 PPTX 文件。",
        "category": "report",
        "scope": "builtin",
        "persona_id": "exec_briefing",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:wiki-audit",
        "command": "/Wiki体检",
        "title": "企业知识库体检与资料整理",
        "description": "检查可见知识库分类结构、近期待处理导入批次及待整理规范建议。",
        "prompt": "请对当前可见的企业知识库和资料导入进度做一次只读体检：统计分类分布、近期未发布或处理中批次，指出缺失主题与整理建议，不自动修改或扩大文档权限。",
        "category": "knowledge",
        "scope": "builtin",
        "persona_id": "wiki_curator",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:contract-risk",
        "command": "/合同风险",
        "title": "合同履约与低回款风控排查",
        "description": "排查低回款合同、临期收款计划与审批登记失败记录，形成履约风控清单。",
        "prompt": "请按我当前授权范围核查在履行合同台账与回款进度：筛选低回款率合同、未来 14 天临期收款节点以及企微审批登记失败单据，按风险等级给出复核清单。",
        "category": "risk",
        "scope": "builtin",
        "persona_id": "contract_legal",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:hikvision-patrol",
        "command": "/海康巡检",
        "title": "海康校园视频设备离线巡检",
        "description": "核查当前可见的海康监控点、编码器离线与在线未录制异常及区域分布。",
        "prompt": "请查询我当前权限可见的海康巡检概览与当前离线明细，统计视频监控点离线、录像机离线及在线未录制数量，按区域排行列出最需优先排查的学校与点位。",
        "category": "ops",
        "scope": "builtin",
        "persona_id": "cs_ticket",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:todo-summary",
        "command": "/待办汇总",
        "title": "跨模块待办与待审核事项汇总",
        "description": "一站式归集站内未读通知、运营待审核、本人未完成任务及在途审批。",
        "prompt": "请帮我只读汇总我名下的全部待办：包括站内未读提醒、运营项目待我审核和本人未完成任务、在途待跟进审批以及重点项目本周未反馈项，按紧急程度排序。",
        "category": "daily",
        "scope": "builtin",
        "persona_id": "omni",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:cs-attribution",
        "command": "/客服归因",
        "title": "客服工单热点与根因归因分析",
        "description": "汇总当前未关闭客服工单与本月故障分类归因，提炼高频设备/网络问题。",
        "prompt": "请查询我当前授权范围内的客服工单 KPI、未关闭超期工单及本月归因分布，生成分类占比图表并提出高频故障的预防建议。",
        "category": "service",
        "scope": "builtin",
        "persona_id": "cs_ticket",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
    {
        "id": "builtin:hr-attendance",
        "command": "/考勤异常",
        "title": "人事考勤与汇报提交核查",
        "description": "按权限核查本月考勤异常及周报/月报未提交人员统计。",
        "prompt": "请按我当前授权范围核查本月考勤异常记录及本期周报/月报提交进度，按部门汇总异常与未交人数并生成待核对明细表，不触发自动催交。",
        "category": "hr",
        "scope": "builtin",
        "persona_id": "hr_attendance",
        "owner_user_id": None,
        "editable": False,
        "deletable": False,
    },
]


def get_persona(persona_id: str | None) -> dict[str, Any] | None:
    if not persona_id:
        return None
    item = _PERSONA_MAP.get(persona_id.strip())
    return copy.deepcopy(item) if item else None


def _visible_menu_keys(db: Session | None, principal: Principal | None) -> set[str]:
    if principal is None:
        return set()
    if db is not None:
        return {page["key"] for page in xiaoju_access.pages(db, principal)}
    return set(principal.menus)


def list_personas(db: Session | None, principal: Principal | None = None, *, include_addon: bool = False) -> list[dict[str, Any]]:
    """返回按当前用户可见菜单智能排序的 10 个岗位专家角色预设。全能模式 `omni` 永远保留并置顶。"""
    visible = _visible_menu_keys(db, principal)
    ranked: list[tuple[tuple[int, int, float, int], dict[str, Any]]] = []
    for idx, raw in enumerate(BUILTIN_PERSONAS):
        required = list(raw.get("required_menus") or [])
        matched = [m for m in required if m in visible]
        is_omni = raw["id"] == "omni"
        recommended = True if is_omni else (bool(matched) if required else True)
        ratio = (len(matched) / len(required)) if required else 1.0
        item = copy.deepcopy(raw)
        if not include_addon:
            item.pop("system_addon", None)
        item["recommended"] = recommended
        item["matched_menus"] = matched
        # 排序键：omni 始终最前；其次 recommended=True 优先；再按匹配菜单数与覆盖率降序；最后保持定义顺序。
        sort_key = (
            0 if is_omni else (1 if recommended else 2),
            -len(matched),
            -ratio,
            idx,
        )
        ranked.append((sort_key, item))
    ranked.sort(key=lambda pair: pair[0])
    return [item for _, item in ranked]


def resolve_persona_prompt(
    persona_id: str | None,
    principal: Principal | None = None,
    *,
    db: Session | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """解析角色预设并返回 `(persona_dict | None, system_prompt_addon)`，供 `xiaoju_service.py` 注入。"""
    persona = get_persona(persona_id)
    if persona is None:
        return None, ""
    skills = "、".join(persona.get("skills") or [])
    parts = [
        f"\n【当前角色预设：{persona['name']}（{persona['badge']}）】",
        persona["system_addon"].strip(),
    ]
    if skills:
        parts.append(f"优先遵循关联技能规范：{skills}。")
    parts.append(_SAFETY_GUARD)
    required = list(persona.get("required_menus") or [])
    if principal is not None and required:
        visible = _visible_menu_keys(db, principal)
        missing = [m for m in required if m not in visible]
        if missing:
            parts.append(
                "注意：当前账号未开通该角色关联的部分业务入口，仅能在已授权菜单与数据范围内查询，"
                "遇未授权模块请直接说明缺少权限，严禁跨权推算。"
            )
    return persona, "\n".join(parts)


def normalize_command(command: str) -> str:
    cleaned = re.sub(r"\s+", "", str(command or "")).strip()
    if not cleaned:
        raise bad_request("快捷指令不能为空")
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    if len(cleaned) > 40 or not _COMMAND_RE.fullmatch(cleaned):
        raise bad_request("快捷指令须以 `/` 开头，长度 2~40 位，仅支持中文、字母、数字、横线与下划线")
    return cleaned


_CATEGORY_LABELS: dict[str, str] = {
    "daily": "日常",
    "finance": "财务",
    "report": "汇报",
    "risk": "风控",
    "tender": "招投标",
    "admin": "行政",
    "data": "数据",
    "knowledge": "知识",
    "ops": "巡检",
    "service": "客服",
    "hr": "人事",
    "custom": "我的",
}


def _category_label(category: str | None) -> str:
    c = str(category or "").strip()
    return _CATEGORY_LABELS.get(c.lower(), c or "其他")


def _serialize_template(row: XiaojuPromptTemplate, principal: Principal | None) -> dict[str, Any]:
    can_delete = False
    if principal is not None:
        if row.scope == "team":
            can_delete = principal.is_admin
        elif row.scope == "personal":
            can_delete = row.owner_user_id == principal.id
    return {
        "id": row.id,
        "command": row.command,
        "title": row.title,
        "description": row.description or "",
        "prompt": row.prompt,
        "category": row.category or "custom",
        "category_label": _category_label(row.category or "custom"),
        "scope": row.scope,
        "owner_user_id": row.owner_user_id,
        "persona_id": row.persona_id,
        "business_enabled": True,
        "editable": can_delete,
        "deletable": can_delete,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def list_templates(
    db: Session,
    principal: Principal,
    *,
    include_builtin: bool = True,
) -> list[dict[str, Any]]:
    """返回当前账号可用的全部 `/` 快捷指令模板（个人模板 + 团队模板 + 内置模板）。"""
    rows = db.scalars(
        select(XiaojuPromptTemplate)
        .where(
            or_(
                (XiaojuPromptTemplate.scope == "personal") & (XiaojuPromptTemplate.owner_user_id == principal.id),
                XiaojuPromptTemplate.scope == "team",
            )
        )
        .order_by(XiaojuPromptTemplate.scope.asc(), XiaojuPromptTemplate.id.desc())
    ).all()
    personal = [_serialize_template(r, principal) for r in rows if r.scope == "personal"]
    team = [_serialize_template(r, principal) for r in rows if r.scope == "team"]
    builtins = []
    if include_builtin:
        for item in BUILTIN_SLASH_TEMPLATES:
            copied = copy.deepcopy(item)
            copied.setdefault("category_label", _category_label(copied.get("category")))
            copied.setdefault("business_enabled", copied.get("category") != "data")
            builtins.append(copied)
    return [*personal, *team, *builtins]


def create_template(
    db: Session,
    principal: Principal,
    *,
    command: str,
    title: str,
    description: str = "",
    prompt: str,
    category: str = "custom",
    scope: str = "personal",
    persona_id: str | None = None,
) -> dict[str, Any]:
    """新增 `/` 快捷指令模板。普通员工只能创建个人模板；团队公共模板仅平台管理员可创建。"""
    scope = (scope or "personal").strip()
    if scope not in {"personal", "team"}:
        raise bad_request("scope 仅支持 personal 或 team")
    if scope == "team" and not principal.is_admin:
        raise forbidden("仅平台管理员可创建团队公共快捷模板")

    cmd = normalize_command(command)
    clean_title = str(title or "").strip()
    clean_desc = str(description or "").strip()
    clean_prompt = str(prompt or "").strip()
    clean_category = str(category or "custom").strip() or "custom"
    clean_persona = str(persona_id).strip() if persona_id else None

    if not clean_title or len(clean_title) > 80:
        raise bad_request("模板标题须为 1~80 字")
    if len(clean_desc) > 200:
        raise bad_request("模板描述不能超过 200 字")
    if not clean_prompt or len(clean_prompt) > 4000:
        raise bad_request("模板指令正文须为 1~4000 字")
    if len(clean_category) > 32:
        raise bad_request("模板分类不能超过 32 字")
    if clean_persona and clean_persona not in _PERSONA_MAP:
        raise bad_request("指定的角色预设不存在")

    if scope == "personal":
        dup = db.scalar(
            select(XiaojuPromptTemplate.id).where(
                XiaojuPromptTemplate.scope == "personal",
                XiaojuPromptTemplate.owner_user_id == principal.id,
                XiaojuPromptTemplate.command == cmd,
            )
        )
        if dup is not None:
            raise conflict(f"个人快捷指令 {cmd} 已存在，请更换指令名")
        total = db.scalar(
            select(func.count())
            .select_from(XiaojuPromptTemplate)
            .where(
                XiaojuPromptTemplate.scope == "personal",
                XiaojuPromptTemplate.owner_user_id == principal.id,
            )
        ) or 0
        if total >= _MAX_PERSONAL_TEMPLATES:
            raise bad_request(f"个人快捷模板最多保存 {_MAX_PERSONAL_TEMPLATES} 条")
        owner_id: int | None = principal.id
    else:
        dup = db.scalar(
            select(XiaojuPromptTemplate.id).where(
                XiaojuPromptTemplate.scope == "team",
                XiaojuPromptTemplate.command == cmd,
            )
        )
        if dup is not None:
            raise conflict(f"团队公共快捷指令 {cmd} 已存在，请更换指令名")
        total = db.scalar(
            select(func.count())
            .select_from(XiaojuPromptTemplate)
            .where(XiaojuPromptTemplate.scope == "team")
        ) or 0
        if total >= _MAX_TEAM_TEMPLATES:
            raise bad_request(f"团队公共快捷模板最多保存 {_MAX_TEAM_TEMPLATES} 条")
        owner_id = None

    row = XiaojuPromptTemplate(
        command=cmd,
        title=clean_title,
        description=clean_desc,
        prompt=clean_prompt,
        category=clean_category,
        scope=scope,
        owner_user_id=owner_id,
        persona_id=clean_persona,
    )
    db.add(row)
    db.flush()
    return _serialize_template(row, principal)


def delete_template(db: Session, principal: Principal, template_id: int) -> dict[str, Any]:
    """删除快捷指令模板：本人删除个人模板，平台管理员删除团队模板。"""
    row = db.get(XiaojuPromptTemplate, template_id)
    if row is None:
        raise not_found("快捷指令模板")
    if row.scope == "team":
        if not principal.is_admin:
            raise forbidden("仅平台管理员可删除团队公共快捷模板")
    else:
        if row.owner_user_id != principal.id:
            raise forbidden("仅可删除本人创建的个人快捷模板")
    before = {"id": row.id, "command": row.command, "title": row.title, "scope": row.scope}
    db.delete(row)
    db.flush()
    return {"deleted": True, "id": template_id, "before": before}
