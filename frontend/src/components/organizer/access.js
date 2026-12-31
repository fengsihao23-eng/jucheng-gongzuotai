// 页面和链接的前置过滤只会收窄入口，单据范围和处理资格仍以服务端为准。
const personal = new Set(['account', 'notifications', 'record_followups', 'wecom_sync'])
const extras = {
  'wecom-sync': 'wecom_sync', 'wecom-api': 'wecom_api', 'linked-record': 'record_followups',
  'collection-followup': 'collections', account: 'account', notifications: 'notifications', xiaoju: 'xiaoju',
}
const sectionMap = { todos:'tasks', monthly:'tasks', digest:'reports' }

export function permittedModule(auth, key) {
  if (!auth.profile || auth.profile.workbench_enabled === false || !key) return false
  if (key === 'xiaoju') return auth.canUseXiaoju
  if (key === 'wecom_api') return auth.hasMenu('admin')
  if (key === 'wecom_sync') return auth.hasSection('workspace', 'wecom_sync')
  if (personal.has(key)) return true
  if (key === 'general_projects') return auth.canAccessGeneralProjects
  if (key === 'projects') return auth.canAccessProjectLedger
  if (key === 'market') return auth.canAccessKeyProjects
  const sections = auth.profile.sections?.[key]
  return auth.hasMenu(key) && (!Array.isArray(sections) || sections.length > 0)
}

function allowedSection(auth, key, query) {
  if (key === 'hr' && query.tab) return auth.hasSection('hr',String(query.tab)) &&
    (query.tab !== 'recruit' || auth.profile.data_scope === 'all')
  if (key === 'receivables' && query.tab === 'sources') return auth.can('receivables:source')
  if (key === 'operations' && sectionMap[query.view]) return auth.hasSection('operations',sectionMap[query.view])
  return true
}

export function currentModule(auth, route, fallback) {
  const key = extras[route.name] || fallback
  return permittedModule(auth,key) && allowedSection(auth,key,route.query) ? key : ''
}

export function safePath(auth, router, path) {
  if (typeof path !== 'string' || !/^\/(?!\/)/.test(path) || /[\\\u0000-\u001f]/.test(path)) return ''
  try {
    const target = router.resolve(path)
    if (!target.name || target.meta.public || target.name === 'forbidden' || !auth.canOpenRoute(target)) return ''
    if (!allowedSection(auth,target.meta.menu,target.query)) return ''
    if (target.name === 'wecom-sync' && target.params.module && !permittedModule(auth,target.params.module)) return ''
    if (target.name === 'tender-projects' && target.query.view === 'competitors' && !auth.hasMenu('competitor_projects')) return ''
    return target.fullPath
  } catch { return '' }
}
