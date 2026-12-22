import { Calendar, Coin, Collection, DataAnalysis, EditPen, Files, List, Notebook, Reading, Search } from '@element-plus/icons-vue'

import { canRoster, rosterPrompt } from '../hr/roster'

export const officePrompts = [
  { title: '查资料', icon: Search, web: true, text: '请整理公开资料，优先核对权威来源，附发布日期和原文链接。\n主题：' },
  { title: '处理文件', icon: Files, text: '请阅读我提供的文件，提炼要点，列出关键数据、出处和待确认项。' },
  { title: '做方案', icon: EditPen, text: '请起草一份可执行方案，列明目标、步骤、时间、预算和风险，整理成 Word。\n主题：' },
]
export function officeSubject(text) {
  const previous = officePrompts.find(p => text.startsWith(p.text))
  return previous ? text.slice(previous.text.length).trimStart() : text
}

// 入口以用户当前能打开的页面和小聚实际开放的操作为准。项目成员有独立入口，
// 不能只比较角色名称，也不能用一个业务菜单推断已获得另一个业务的权限。
export function quickActions(auth, catalog, from, drawer = false) {
  const roster = { title: '录入员工档案', desc: '导入登记表，核对后写入人事中心', icon: Files, text: rosterPrompt }
  if (!catalog.runtime?.available && catalog.runtime?.features?.includes('roster_preview') && canRoster(auth)) return [roster]
  const allowed = new Set(catalog.business_operations || [])
  const has = (...ids) => ids.every(id => allowed.has(id))
  const path = (from || '').split(/[?#]/)[0]
  const menu = key => auth.hasMenu(key)
  const section = key => auth.hasSection('operations', key)
  const choices = []
  function add(page, ok, title, desc, icon, text) {
    if (ok) choices.push({ title, desc, icon, text, local: path === page || path.startsWith(page + '/') })
  }

  const tasks = section('tasks') && has('operations.operation_tasks')
  const contracts = menu('contracts') && has('contracts.signing')
  const collections = menu('collections') && has('collections.collection_board')
  const service = menu('service')
  const personal = []
  if (tasks) {
    personal.push({ title: '梳理待办', desc: '按期限列出我的运营任务', icon: List, text: '请查询我待反馈的运营任务，按截止日期和优先级列出，标明项目、进展和下一步。' })
  } else if (has('notify.my_notifications')) {
    personal.push({ title: '梳理通知', desc: '提取未读通知中的待办与期限', icon: List, text: '请查看我的未读通知，不要标记已读。按时间列出需要我处理的事项、期限和来源。' })
  }

  add('/contracts', contracts && collections, '经营分析', '对比本月签约与实际回款', DataAnalysis, '请对比本月签约与实际回款，生成图表并注明数据更新时间和统计口径。预估回款单独列示。')
  add('/contracts', contracts && !collections, '签约分析', '汇总本月、本周与今日签约', DataAnalysis, '请汇总本月、本周与今日的签约金额和合同数，注明统计口径和数据更新时间。')
  add('/collections', collections && (!contracts || drawer || path.startsWith('/collections')), '回款分析', '区分已收、未收和预计回款', DataAnalysis, '请对比本月已回款与本月、次月预估回款，另列未收重点项目。')
  add('/collections', menu('collections') && has('business_workbook.collection_progress_brief'), '逐笔回款汇报', '列出未收原因和下一步安排', Notebook, '逐笔回款汇报')
  add('/collections', menu('collections') && has('business_workbook.overdue_collection_nodes'), '超时未反馈节点', '核对逾期跟进事项', List, '请查询已超时未反馈的回款合同节点，按负责人和期限列出。')
  add('/receivables', menu('receivables') && has('receivables.invoices'), '开票核对', '查看本月开票及未收款明细', Coin, '请查询本月开票情况，按客户列出已开票未收款项。')
  add('/board', menu('board') && has('board.overview'), '经营看板', '提炼当前看板的关键变化', DataAnalysis, '请根据我能查看的经营看板，整理本月关键指标和需要跟进的问题，注明数据来源。')
  add('/performance', menu('performance') && has('performance.overview'), '业绩概览', '梳理本月业绩变化', DataAnalysis, '请根据本月业绩概览整理关键数据、变化和下一步建议。')
  add('/opportunities', menu('opportunities') && has('opportunities.list_'), '商机盘点', '汇总当前商机和跟进重点', List, '请按阶段整理当前商机，列出需要优先跟进的机会。')
  add('/profit', menu('profit') && has('reports.profit'), '项目利润排行', '按项目对比可见利润数据', DataAnalysis, '请查询本月我可见的项目利润，绘制排行图并注明统计口径。')
  add('/service', service && has('service.register'), '登记工单', '核对故障描述后提交', List, '请登记一张客服工单，整理好之后等我确认。\n故障描述：')
  add('/service', service && has('cs_workbench.consult_summary', 'cs_workbench.consult_pending'), '日常咨询分析', '查看咨询分类和待处理记录', Collection, '请汇总本月日常咨询数量和类型，列出高频问题和待处理记录。')
  add('/service/xft', service && has('cs_workbench.xft_summary'), '校付通咨询', '查看本月咨询分布与变化', DataAnalysis, '请查询本月校付通咨询，按类别汇总成图表。')
  add('/service/performance', service && has('cs_workbench.performance'), '客服绩效', '核对本月客服指标与口径', DataAnalysis, '整理本月客服绩效，注明各项指标统计口径并导出 Excel。')
  add('/service', service && has('service.tickets'), '客服工单', '按类别梳理未完成工单', List, '请整理尚未完成的客服工单，列出问题类别和跟进重点。')
  add('/technical-orders', menu('technical_orders') && has('technical_orders.monthly_orders'), '技术工单', '汇总本月接单和完成情况', List, '请汇总我能查看的本月技术工单，列出接单和完成情况。')
  const vehicles = auth.hasSection('hr', 'vehicles')
  add('/hr', vehicles && has('vehicles.dashboard'), '车辆管理', '核对保险年检与保养提醒', Calendar, '请查询我能查看的车辆，按紧急程度列出保险、年检、保养日期和里程提醒，并汇总本月用车和费用。')
  add('/hr', vehicles && auth.can('hr:write') && has('vehicles.add_event'), '登记加油', '核对实加量和已通过的审批', Notebook, '请核对这辆车是否已有加油审批，整理加油记录，避免重复计费，等我确认后再写入。\n车牌、日期、金额、升数、里程：')
  add('/hr', auth.hasSection('hr', 'attendance') && has('hr.exceptions'), '考勤异常', '按异常类型汇总本月考勤', Calendar, '请统计本月考勤异常，按类型汇总并列出需要核实的事项。')
  add('/hr', auth.hasSection('hr', 'alerts') && has('hr.alerts'), '到期预警', '列出待处理的人事提醒', List, '请按日期整理待处理的人事到期预警。')
  add('/journal', menu('journal') && has('journal.view'), '出纳日记账', '核对今日收支与余额', Coin, '请根据今天的出纳日记账汇总收支和余额，注明账目来源。')
  add('/expenses', menu('expenses') && has('expenses.list_expenses'), '报销汇总', '按类别整理本月报销记录', Coin, '请汇总本月已审批的报销记录，列出主要费用类别与金额。')
  add('/reports', menu('reports') && has('reports.list_reports'), '查找报表', '查看本月可用的报表', Reading, '请列出我能查看的本月报表、生成时间和对应期间。')
  add('/operations', section('reports') && has('operations.operation_digest'), '运营周报', '汇总本周进展与下周计划', Notebook, '请查询本周我参与的运营项目进展，整理成 Word 周报，列出风险和下周安排。')
  add('/operations', section('income') && has('operations.income_board'), '校园营收趋势图', '按月份和区域对比营收', DataAnalysis, '请查询我可见的运营项目校园实际营收，绘制月度和区域对比图。')
  add('/projects', auth.canAccessProjectLedger && has('projects.list_projects'), '项目台账', '按状态梳理可见项目的进展', List, '请查询我能查看的项目台账，按项目状态汇总进展和风险，注明负责人。')
  add('/market', auth.canAccessKeyProjects && has('market.board'), '重点项目周报', '核对项目进展和风险', Notebook, '请根据我能查看的重点项目本周进展与风险，整理成 Word 周报。')
  add('/general-projects', auth.canAccessGeneralProjects && has('market.board'), '一般项目周报', '汇总我参与的一般项目', Notebook, '请根据我能查看的一般项目，整理本周进展、风险和下周计划。')
  add('/kb', menu('kb') && has('kb.search'), '查公司制度', '从知识库查流程和依据', Reading, '请从知识库查找公司报销流程，列明所需材料、时限与制度出处。')
  add('/imports', menu('imports') && has('imports.batches'), '资料导入进度', '核对本人资料的处理状态', Files, '请查询我最近导入的资料，标出处理失败和待确认的批次。')
  add('/notifications', has('notify.my_approvals'), '我的审批', '查看我提交的审批进度', List, '请整理我提交的审批，按进度列出仍待处理的事项。')
  add('/notifications', has('notify.my_expenses'), '我的报销', '核对本人最近的报销状态', Coin, '请按状态整理我最近提交的报销记录及付款情况。')

  const common = [
    { personal: true, title: '整理周报', desc: '根据你提供的记录生成文稿', icon: Calendar, text: '请根据我提供的工作记录整理一份 Word 周报。缺少的信息先向我确认。' },
    { personal: true, title: '准备会议', desc: '将讨论要点整理成议程', icon: Notebook, text: '请把我接下来提供的讨论要点整理成会议议程，列出需要决策的问题。' },
    { personal: true, title: '润色文稿', desc: '精简表达并保留原意', icon: Reading, text: '请帮我润色接下来提供的文稿，保留原意、数字和关键日期。' },
  ]
  const local = choices.filter(item => item.local)
  const other = choices.filter(item => !item.local)
  const ordered = drawer ? [...local, ...personal] : [...personal, ...local]
  const vehiclePage = path === '/hr' && new URLSearchParams((from || '').split('?')[1]).get('tab') === 'vehicles'
  if (canRoster(auth) && !vehiclePage) ordered.unshift(roster)
  if (vehiclePage) {
    const priority = item => ['车辆管理','登记加油'].includes(item.title) ? 0 : 1
    ordered.sort((a, b) => priority(a) - priority(b))
  }
  if (!drawer) ordered.unshift({ title: '分析文件', desc: '提取要点、核对多份资料', icon: Files, upload: true })
  return [...ordered, ...other, ...common].slice(0, drawer ? 3 : 4)
}

export function canOpenPage(auth, router, path) {
  if (typeof path !== 'string' || !/^\/(?!\/)/.test(path)) return false
  const route = router.resolve(path)
  return route.name && !route.meta.public && !['xiaoju', 'forbidden'].includes(route.name) && auth.canOpenRoute(route)
}
