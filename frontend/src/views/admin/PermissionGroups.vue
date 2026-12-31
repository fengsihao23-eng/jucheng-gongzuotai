<template>
  <div class="permission-groups" aria-label="按模块配置权限">
    <el-input v-model="search" clearable placeholder="搜索模块、功能或操作，如财务核对" aria-label="搜索权限" />
    <p v-if="!filtered.length" class="jc-muted">没有找到匹配的权限，请换个关键词。</p>
    <div v-for="section in filtered" :key="section.title" class="permission-section">
      <h5 v-if="section.title">{{ section.title }}</h5>
      <div class="permission-grid">
        <section v-for="group in section.items" :key="group.path || group.key || group.id || 'other'" class="permission-group">
          <div class="group-heading">
            <el-checkbox v-if="group.key || group.anyMenu || group.account" :model-value="menuChecked(group)"
                         :disabled="menuLocked(group)"
                         @change="value => toggleMenu(group, value)">{{ group.label }}</el-checkbox>
            <b v-else>{{ group.label }}</b>
            <el-checkbox v-if="childCount(group)" :model-value="allSelected(group)"
                         :indeterminate="someSelected(group) && !allSelected(group)"
                         :aria-label="group.label + '全选'" @change="value => selectAll(group, value)">全选</el-checkbox>
            <span v-if="group.key === 'xiaoju'" class="assistant-state jc-small" aria-live="polite">{{ assistantState }}</span>
          </div>
          <p v-if="group.hint" class="jc-muted jc-small group-hint">{{ group.hint }}</p>
          <p v-if="group.details?.length" class="jc-muted jc-small group-hint">含{{ group.details.join('、') }}，沿用本模块数据范围。</p>
          <div v-if="Object.keys(group.sections).length" class="group-options">
            <el-checkbox v-for="(label, key) in group.sections" :key="key"
                         :model-value="hasSection(group, key)"
                         @change="value => toggleSection(group, key, value)">{{ label }}</el-checkbox>
          </div>
          <p v-if="group.key === 'contracts'" class="jc-muted jc-small group-hint">
            右键修改经营业绩项目需要输入删除密码。此项与编辑合同、修改回款项目和删除权限分别授权。
          </p>
          <p v-if="group.key === 'collections'" class="jc-muted jc-small group-hint">
            修改回款项目数据需要输入删除密码。该权限不包含删除操作。
          </p>
          <p v-if="group.key === 'operations'" class="jc-muted jc-small group-hint">项目查看按团队和「允许查看所有项目」授权。项目团队成员默认可反馈其可见的任务，可单独取消反馈权限。</p>
          <p v-if="group.sections.funds" class="jc-muted jc-small group-hint">经费与审批还需「报销归集」和「项目台账」查看权限。</p>
          <div v-if="Object.keys(group.buttons).length" class="group-options actions">
            <el-checkbox v-for="(label, key) in group.buttons" :key="key" v-show="key !== 'profit:operations_read' || !modelValue.buttons.includes('profit:all_statements')"
                         :model-value="(!group.key || menuChecked(group)) && modelValue.buttons.includes(key)"
                         :disabled="Boolean(group.key) && !menuChecked(group)"
                         @change="value => toggleButton(key, value)">{{ label }}</el-checkbox>
          </div>
          <p v-if="group.key === 'profit'" class="jc-muted jc-small group-hint">
            「财务核对」可调整收入、成本、费用、税费和利润。「经营数据管理」可增补明细。原始账目保持不变。归档、删除和恢复另需历史项目报表、登记项目成本权限与操作密码。
          </p>
          <p v-if="!childCount(group) && !group.hint" class="jc-muted jc-small group-hint">勾选后可查看此模块</p>
        </section>
      </div>
    </div>
  </div>
</template>
<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { MENU_GROUPS } from '@/config/menu'

const props = defineProps({
  modelValue: { type: Object, required: true },
  groups: { type: Array, default: () => [] },
  systemManagement: Boolean,
  workbenchEnabled: Boolean,
  starter: Boolean,
  assistantState: String,
})
const emit = defineEmits(['update:modelValue'])
const catalog = computed(() => new Map(props.groups.map(group => [group.key, group])))

// 侧栏子入口由父模块的分项控制，避免同一路径再从路由目录重复生成。
const routes = useRouter().getRoutes()
const covered = new Set(MENU_GROUPS.flatMap(g => g.items.flatMap(item => [item.path, ...(item.children || []).map(c => c.path)])))
const extraEntries = routes.filter(({ path, name, meta }) =>
  meta.permissionGroup && !meta.workspace && name !== 'xiaoju' && !covered.has(path)).map(({ path, meta }) => ({
  path, key: meta.menu, anyMenu: meta.anyMenu, label: meta.title, title: meta.permissionGroup,
  account: !meta.menu && !meta.anyMenu && !meta.feedbackOverlay,
  recordScope: meta.feedbackOverlay,
}))
const navigationGroups = MENU_GROUPS.map(({ title, items }) => ({
  title, items: [...items.filter(item => !item.workspace), ...extraEntries.filter(entry => entry.title === title)],
}))
const entriesByKey = new Map()
for (const { items } of navigationGroups) {
  for (const item of items) {
    if (!item.key || item.anyMenu) continue
    if (!entriesByKey.has(item.key)) entriesByKey.set(item.key, [])
    entriesByKey.get(item.key).push(item)
  }
}
const menuLabel = key => entriesByKey.get(key)?.[0].label || catalog.value.get(key)?.label || key
const quoted = label => `「${label}」`
const sections = computed(() => {
  const projectActions = props.groups.find(group => group.id === 'project-actions')
  const workspace = props.groups.find(group => group.id === 'workspace')
  const navigation = navigationGroups.map(({ title, items }) => ({
    title,
    items: [...items.map(item => {
      const siblings = entriesByKey.get(item.key) || []
      const ownsControls = siblings[0] === item
      const config = ownsControls ? catalog.value.get(item.key) : null
      const linked = siblings.filter(peer => peer !== item).map(peer => quoted(peer.label))
      let hint = item.hint || ''
      if (item.key === 'admin') hint = item.path === '/admin'
        ? '由「系统管理授权」角色开通，含账号与角色、删除密码、字典与口径、数据源、机器人授权续期、定时任务和操作审计。'
        : '使用系统管理授权，实际可用接口还取决于企业微信应用授权。'
      else if (item.key === 'xiaoju') hint = '工作台启用后默认可用，查询和操作沿用此账号的业务权限。'
      else if (item.key === 'kb') hint = '工作台启用后可使用部门知识库、知识图谱和跨部门资料申请，具体文档沿用部门和共享范围。'
      else if (item.account) hint = '账号启用工作台后可使用。'
      else if (item.recordScope) hint = '按业务记录权限及参与人范围开放。'
      else if (item.anyMenu) hint = `随${item.anyMenu.map(key => quoted(menuLabel(key))).join('或')}开通。`
      else if (linked.length) hint = `与${linked.join('、')}共用查看权限。`
      else if (item.key === 'market') hint = '项目团队成员还可查看本人参与的重点项目。'
      const details = ownsControls ? routes.filter(r => r.meta.menu === item.key && !covered.has(r.path)
        && !r.meta.permissionGroup && r.meta.title).map(r => r.meta.title) : []
      return { ...item, sections: config?.sections || {}, buttons: config?.buttons || {}, hint, details }
    }), ...(title === '市场与项目' && projectActions ? [projectActions] : []),
    ...(title === '公共' && workspace ? [workspace] : [])],
  }))
  const extra = props.groups.filter(group => group !== projectActions && group !== workspace && !entriesByKey.has(group.key))
  if (extra.length) navigation.push({ title: '其他权限', items: extra })
  return navigation
})
const search = ref('')
const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  if (!term) return sections.value
  return sections.value.map(({ title, items }) => ({
    title, items: items.filter(g => [title, g.label, g.hint, ...(g.details || []),
      ...Object.values(g.sections), ...Object.values(g.buttons)].some(v => v?.toLowerCase().includes(term))),
  })).filter(group => group.items.length)
})
const sectionKey = group => group.key || group.id
function menuChecked(group) {
  if (group.id === 'workspace') return true
  if (group.key === 'kb') return props.workbenchEnabled
  if (group.key === 'admin') return props.workbenchEnabled && props.systemManagement
  if (group.key === 'xiaoju') return props.workbenchEnabled
  if (group.account) return props.workbenchEnabled
  return (group.anyMenu || [group.key]).some(key => props.modelValue.menus.includes(key))
}
const menuLocked = group => (group.key === 'portal' && !props.starter) || group.key === 'xiaoju' ||
  group.key === 'admin' || group.key === 'kb' || !!group.anyMenu || !catalog.value.has(group.key)
const countedButtons = group => Object.keys(group.buttons).filter(key => key !== 'profit:operations_read')
const childCount = group => Object.keys(group.sections).length + countedButtons(group).length
const hasSection = (group, key) => menuChecked(group) &&
  (props.modelValue.sections?.[sectionKey(group)] || Object.keys(group.sections)).includes(key)
const selectedCount = group => Object.keys(group.sections).filter(key => hasSection(group, key)).length +
  countedButtons(group).filter(key => (!group.key || menuChecked(group)) && props.modelValue.buttons.includes(key)).length
const someSelected = group => selectedCount(group) > 0
const allSelected = group => selectedCount(group) === childCount(group) && (!group.key || menuChecked(group))
const change = patch => emit('update:modelValue', { ...props.modelValue, ...patch })
function sharedWithEnabledMenu(group, key, menus) {
  return props.groups.some(peer => peer.key && peer.key !== group.key && menus.has(peer.key) && Object.hasOwn(peer.buttons, key))
}
function toggleMenu(group, value) {
  if (menuLocked(group)) return
  const menus = new Set(props.modelValue.menus)
  const buttons = catalog.value.get(group.key).buttons
  value ? menus.add(group.key) : menus.delete(group.key)
  const sections = { ...props.modelValue.sections }
  if (value && group.key === 'profit') sections.profit = ['operating']
  else delete sections[group.key]
  change({ menus: [...menus], sections: Object.keys(sections).length ? sections : null,
    buttons: props.modelValue.buttons.filter(key => value || !Object.hasOwn(buttons, key) || sharedWithEnabledMenu(group, key, menus)) })
}
function selectAll(group, value) {
  const menus = new Set(props.modelValue.menus), buttons = new Set(props.modelValue.buttons)
  if (group.key && value) menus.add(group.key)
  else if (group.key && !['portal', 'kb', 'xiaoju'].includes(group.key)) menus.delete(group.key)
  Object.keys(group.buttons).forEach(key => {
    if (value && key !== 'profit:operations_read') buttons.add(key)
    else if (!sharedWithEnabledMenu(group, key, menus)) buttons.delete(key)
  })
  change({ menus: [...menus], buttons: [...buttons], sections: Object.keys(group.sections).length
    ? { ...props.modelValue.sections, [sectionKey(group)]: value ? Object.keys(group.sections) : [] } : props.modelValue.sections })
}
function toggleSection(group, key, value) {
  const parent = sectionKey(group)
  const selected = new Set(menuChecked(group) ? props.modelValue.sections?.[parent] || Object.keys(group.sections) : [])
  value ? selected.add(key) : selected.delete(key)
  const menus = new Set(props.modelValue.menus)
  if (group.key && value) menus.add(group.key)
  if (!selected.size && ['service', 'technical_orders'].includes(group.key)) return toggleMenu(group, false)
  const buttons = parent === 'profit' && key === 'operating' && !value
    ? props.modelValue.buttons.filter(item => item !== 'profit:operations_read') : props.modelValue.buttons
  change({ menus: [...menus], buttons, sections: { ...props.modelValue.sections, [parent]: [...selected] } })
}
function toggleButton(key, value) {
  const selected = new Set(props.modelValue.buttons)
  value ? selected.add(key) : selected.delete(key)
  if (key === 'profit:all_statements' && value) selected.delete('profit:operations_read')
  if (['profit:operations_read', 'profit:all_statements'].includes(key) && value && props.modelValue.sections?.profit) {
    const profit = [...new Set([...props.modelValue.sections.profit, 'operating'])]
    return change({ buttons: [...selected], sections: { ...props.modelValue.sections, profit } })
  }
  change({ buttons: [...selected] })
}
</script>
<style scoped>
.permission-groups { display: grid; gap: 18px; width: 100%; }
.permission-section h5 { margin: 0 0 6px; font-size: 14px; line-height: 24px; }
.permission-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.permission-group:only-child { grid-column: 1 / -1; }
.permission-group { min-width: 0; border: 1px solid var(--jc-line); border-radius: 8px; padding: 12px 14px; }
.group-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.assistant-state { color: var(--jc-brand); white-space: nowrap; }
.group-heading :deep(.el-checkbox__label) { font-weight: 600; font-size: 14px; }
.group-hint { margin: 2px 0 0; line-height: 1.55; }
.group-options { display: flex; flex-wrap: wrap; gap: 2px 14px; margin-top: 8px; }
.group-options.actions { border-top: 1px solid var(--jc-line-2); padding-top: 8px; }
.permission-group :deep(.el-checkbox) { margin-right: 0; height: auto; min-height: 30px; min-width: 0; }
.permission-group :deep(.el-checkbox__label) { white-space: normal; overflow-wrap: anywhere; line-height: 1.5; }
@media (max-width: 650px) { .permission-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
