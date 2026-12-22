// 所有列表和表单仅使用接口返回的部门。名称可能重名，选项和筛选都按编码。
export function departmentOptions(meta) {
  const list = meta.departments || []
  const lookup = new Map(list.map(d => [d.code, d]))
  const paths = list.map(d => {
    const names = [d.name], seen = new Set([d.code])
    let parent = lookup.get(d.parent_code)
    while (parent && !seen.has(parent.code)) {
      names.unshift(parent.name)
      seen.add(parent.code)
      parent = lookup.get(parent.parent_code)
    }
    return { ...d, label: names.join(' / ') }
  })
  const labels = new Set(), repeated = new Set()
  for (const d of paths) {
    if (labels.has(d.label)) repeated.add(d.label)
    labels.add(d.label)
  }
  return paths.map(d => repeated.has(d.label) ? { ...d, label: d.label + ' · ' + d.code } : d)
}

export function documentScope(meta, source) {
  const privateOnly = source?.visibility === 'private'
  const code = source?.visible_depts?.length === 1 ? source.visible_depts[0] : null
  const selected = !privateOnly && meta.departments?.some(d => d.code === code)
  return { visibility: privateOnly ? 'private' : 'dept', visible_depts: selected ? [code] : [], visible_roles: [] }
}

export const validScope = (meta, form) => form.visibility === 'private' ||
  (form.visibility === 'dept' && form.visible_depts?.length === 1 && meta.departments?.some(d => d.code === form.visible_depts[0]))

export function grouped(items, key) {
  const groups = new Map()
  for (const item of items) {
    const id = key(item)
    if (!groups.has(id)) groups.set(id, [])
    groups.get(id).push(item)
  }
  return groups
}

const colors = ['#3868d8', '#e6584c', '#e19d25', '#25986d', '#795dc1', '#c0508c', '#277e99', '#83674e']
export const groupColor = i => colors[i % colors.length]
