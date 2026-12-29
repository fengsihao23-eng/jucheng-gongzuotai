// 侧边菜单（分组）。key 与后端 app/core/permissions.py MENUS 一致，按用户 menus 过滤。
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
      { key: 'receivables', path: '/receivables', label: '开票回款' },
      { key: 'expenses', path: '/expenses', label: '报销归集' },
      { key: 'flows', path: '/flows', label: '流水核对' },
      { key: 'journal', path: '/journal', label: '出纳日记账' },
      { key: 'profit', path: '/profit', label: '项目利润' },
      { key: 'finance_data', path: '/finance-data', label: '财务数据' },
    ],
  },
  {
    title: '市场与项目',
    items: [
      { key: 'operations', path: '/operations', label: '运营项目' },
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
      { key: 'tender', path: '/tender', label: '标书助手' },
      {
        key: 'technical_orders', path: '/technical-orders', label: '技术部工单',
        children: [{ key: 'technical_orders', path: '/technical-orders/hikvision', label: '一键报警无人值守' }],
      },
      // 客服部是不可点击的分组标签（同「部门场景」标题），不挂页面链接；
      // children 由 MainLayout 缩进展示、始终展开，权限配置页只读取本层 key/label。
      {
        key: 'service', label: '客服部',
        children: [
          { key: 'service', path: '/service/consult', label: '日常咨询总汇' },
          { key: 'service', path: '/service/xft', label: '校付通咨询总汇' },
          { key: 'service', path: '/service/performance', label: '客服绩效' },
        ],
      },
      { key: 'hr', path: '/hr', label: '人事中心' },
    ],
  },
  {
    title: '报表与记录',
    items: [
      { key: 'reports', path: '/reports', label: '报表中心' },
      { key: 'submissions', path: '/submissions', label: '汇报提交' },
      { key: 'approvals', path: '/approvals', label: '审批台账' },
      { key: 'performance', path: '/performance', label: '业绩与运营' },
      { key: 'clean', path: '/clean', label: '数据清洗' },
      { key: 'operation_records', path: '/operation-records', label: '操作记录' },
    ],
  },
  {
    title: '公共',
    items: [
      { key: 'xiaoju', label: '小聚', permissionOnly: true },
      { key: 'xiaoju', path: '/meetings', label: '共享会议库', alwaysVisible: true },
      { key: 'xiaoju_governance', path: '/xiaoju-governance', label: '小聚治理与早报', anyMenu: ['xiaoju'], alwaysVisible: true },
      { key: 'kb', path: '/kb', label: '知识库' },
      { key: 'imports', path: '/imports', label: '资料导入' },
      { key: 'mcp', path: '/workbuddy', label: 'WorkBuddy 接入' },
      { key: 'admin', path: '/admin', label: '系统管理' },
    ],
  },
]

export function canSeeMenu(item, hasMenu, isAdmin) {
  return (!item.adminOnly || isAdmin) && (item.alwaysVisible || (item.anyMenu || [item.key]).some(hasMenu))
}

export const PROJECT_MENUS = ['operations', 'market', 'projects', 'general_projects', 'history_projects', 'tender_projects']

export function visibleMenuLabels(keys, isAdmin) {
  const granted = new Set(keys)
  return MENU_GROUPS.flatMap(group => group.items
    .filter(item => canSeeMenu(item, key => granted.has(key), isAdmin))
    .map(item => item.label))
}
