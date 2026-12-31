// 侧栏和权限配置共用目录。key 对应菜单，section 和 workspace 对应服务端功能小项。
export const MENU_GROUPS = [
  { title: '', items: [{ key: 'portal', path: '/', label: '工作台' }] },
  {
    title: '经营',
    items: [
      { key: 'contracts', path: '/contracts', label: '经营业绩' },
      { key: 'collections', path: '/collections', label: '回款情况' },
      { key: 'opportunities', path: '/opportunities', label: '商机信息' },
      { key: 'tender_projects', path: '/tender-projects', label: '招标与在建', hint: '控制「招标项目」和「在建项目」页签。对手信息可单独授权。' },
      { key: 'competitor_projects', label: '对手信息', permissionOnly: true, hint: '在「招标与在建」页打开。' },
      { key: 'board', path: '/board', label: '经营看板' },
    ],
  },
  {
    title: '财务',
    items: [
      { key: 'receivables', path: '/receivables', label: '开票回款', hint: '开票台账、收款记录明细、二维码收款明细等账表还需全公司数据范围。' },
      { key: 'expenses', path: '/expenses', label: '报销归集' },
      { key: 'flows', path: '/flows', label: '流水核对', hint: '包括核对工作台、全部流水和导入记录。' },
      { key: 'journal', path: '/journal', label: '出纳日记账', hint: '银行收入日记账、银行支出日记账和现金日记账还需全公司数据范围。' },
      { key: 'profit', path: '/profit', label: '项目利润',
        hint: '财务核对和明细维护按项目成本、税务上传权限执行。归档、删除与恢复还需历史项目报表、项目成本权限和操作密码。生成周利润表另需报表中心与生成报表权限。' },
      { key: 'finance_data', path: '/finance-data', label: '财务数据', hint: '包括柠檬云同步、科目余额表、税务申报、项目成本登记和源表核对。' },
    ],
  },
  {
    title: '市场与项目',
    items: [
      { key: 'operations', path: '/operations', label: '运营项目', hint: '售后处理登记仅在已绑定的体育综合项目中开放。一键报警欠费催收沿用欠款维护权限。各项目仍按已启用的功能显示。' },
      { key: 'market', path: '/market', label: '重点项目' },
      { key: 'general_projects', path: '/general-projects', label: '一般项目', hint: '项目成员可访问自己参与的一般项目。' },
      { key: 'projects', path: '/projects', label: '项目台账', hint: '项目成员可访问自己参与的台账项目。' },
      { key: 'history_projects', path: '/history-projects', label: '历史项目' },
      { key: 'intel', path: '/intel', label: '竞品情报' },
      { key: 'reviews', path: '/reviews', label: '项目复盘' },
    ],
  },
  {
    title: '部门场景',
    items: [
      { key: 'tender', path: '/tender', label: '标书助手', hint: '包括合规检查、方案生成、文档库和售前资料库。' },
      {
        key: 'technical_orders', path: '/technical-orders', label: '技术部工单', section: 'orders',
        hint: '无人值守还需巡检参与人或工单管理资格。仅开通巡检不会同时开放工单明细。',
        children: [{ key: 'technical_orders', section: 'hikvision', path: '/technical-orders/hikvision', label: '一键报警无人值守' }],
      },
      {
        key: 'service', label: '客服部', hint: '可分别开放工单、日常咨询、校付通和绩效。处理工单还需操作授权。',
        children: [
          { key: 'service', section: 'tickets', path: '/service', label: '客服工单' },
          { key: 'service', section: 'consult', path: '/service/consult', label: '日常咨询总汇' },
          { key: 'service', section: 'xft', path: '/service/xft', label: '校付通咨询总汇' },
          { key: 'service', section: 'performance', path: '/service/performance', label: '客服绩效' },
        ],
      },
      { key: 'hr', path: '/hr', label: '人事中心', hint: '招聘还需全公司数据范围。车辆管理沿用人事中心的功能小项。' },
    ],
  },
  {
    title: '报表与记录',
    items: [
      { key: 'reports', path: '/reports', label: '报表中心', hint: '各类报表仍需相应业务查看权限，手动生成需另勾选生成报表。' },
      { key: 'submissions', path: '/submissions', label: '汇报提交', hint: '包括日报、周报和月报统计。催交人员仍按当期应交名单确定。' },
      { key: 'approvals', path: '/approvals', label: '审批台账' },
      { key: 'performance', path: '/performance', label: '业绩与运营', hint: '包括业绩统计和项目运营看板。' },
      { key: 'clean', path: '/clean', label: '数据清洗' },
      { key: 'operation_records', path: '/operation-records', label: '操作记录' },
    ],
  },
  {
    title: '公共',
    items: [
      { key: 'xiaoju', label: '小聚', permissionOnly: true },
      { key: 'meetings', workspace: 'meetings', path: '/meetings', label: '共享会议库' },
      { key: 'xiaoju_governance', workspace: 'xiaoju_governance', path: '/xiaoju-governance', label: '小聚治理与早报' },
      { key: 'kb', path: '/kb', label: '知识库' },
      { key: 'imports', path: '/imports', label: '资料导入', hint: '包括上传、从企业微信导入与处理记录，审核仍按资料权限执行。' },
      { key: 'mcp', path: '/workbuddy', label: 'WorkBuddy 接入', hint: '包括 MCP 接入配置、工具注册表和调用审计。可调用的工具还受注册表和业务授权限制。' },
      { key: 'admin', path: '/admin', label: '系统管理' },
    ],
  },
]

export function canSeeMenu(item, hasMenu, isAdmin, hasSection = () => true) {
  if (item.workspace) return hasSection('workspace', item.workspace)
  return (!item.adminOnly || isAdmin) && (item.anyMenu || [item.key]).some(hasMenu)
}

export const PROJECT_MENUS = ['operations', 'market', 'projects', 'general_projects', 'history_projects', 'tender_projects']

export function visibleMenuLabels(keys, isAdmin, sections = null, enabled = true) {
  const granted = new Set(keys)
  if (!enabled) return []
  const allowed = (key, section) => !sections?.[key] || sections[key].includes(section)
  return MENU_GROUPS.flatMap(group => group.items
    .filter(item => canSeeMenu(item, key => granted.has(key), isAdmin, allowed))
    .flatMap(item => [
      ...(!item.section || allowed(item.key, item.section) ? [item.label] : []),
      ...(item.children || []).filter(child => allowed(item.key, child.section)).map(child => child.label),
    ]))
}
