<template>
  <aside class="side jc-noprint" :class="{ mobile }">
    <div class="brand-row">
      <router-link v-if="auth.hasMenu('portal')" to="/" class="brand" aria-label="聚成工作台" @click="emit('close')">
        <JcLogo :size="mobile ? 39 : 50" />
      </router-link>
      <div v-else class="brand"><JcLogo :size="mobile ? 39 : 50" /></div>
      <button v-if="mobile" type="button" class="close" aria-label="关闭导航菜单" @click="emit('close')">
        <el-icon :size="22"><Close /></el-icon>
      </button>
      <div v-else id="sidebar-toggle-slot" />
    </div>
    <div v-if="mobile && searchable" class="search">
      <el-input v-model="query" :prefix-icon="Search" clearable placeholder="搜索菜单" aria-label="搜索菜单" />
    </div>
    <nav ref="nav" aria-label="主导航">
      <div v-for="g in displayed" :key="g.title" class="group">
        <div v-if="g.title" class="gt">{{ g.title }}</div>
        <template v-for="m in g.items" :key="m.key">
          <router-link v-if="m.path" :to="m.path" class="item" :class="{ active: isActive(m), home: m.path === '/' }"
                       @click="emit('close')">
            <span class="bar" />
            <el-icon v-if="mobile && m.path === '/'" :size="18"><House /></el-icon>
            {{ m.label }}
          </router-link>
          <!-- 客服部等无路径的分组始终展开 -->
          <div v-if="m.children" class="children">
            <div v-if="!m.path" class="gt">{{ m.label }}</div>
            <router-link v-for="c in m.children" :key="c.label"
                         :to="c.alarm ? '/operations/' + alarmEntry.project_id + '?tab=arrears' : c.path"
                         class="item sub" :class="{ active: c.alarm ? isAlarmActive : route.path === c.path }"
                         @click="emit('close')">
              <span class="bar" />{{ c.label }}
            </router-link>
          </div>
        </template>
      </div>
      <p v-if="!displayed.length && query" class="empty" role="status">未找到匹配的菜单</p>
    </nav>
    <slot />
    <div class="side-foot jc-muted jc-small">
      <div v-if="mode === 'mock' && !route.meta.workbookView && !['technical-orders', 'hikvision-monitor'].includes(route.name)">测试数据</div>
      <div v-else>各模块显示实际数据来源</div>
      <div>v2.0 · 广东聚成数智</div>
    </div>
  </aside>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Close, House, Search } from '@element-plus/icons-vue'
import { useAuth } from '@/store/auth'
import { MENU_GROUPS, canSeeMenu } from '@/config/menu'

const props = defineProps({ mobile: Boolean, mode: String, alarmEntry: Object })
const emit = defineEmits(['close'])
const route = useRoute()
const auth = useAuth()
const nav = ref(null)
const query = ref('')
const visibleChildren = (m) => m.children.filter(c =>
  c.alarm ? Boolean(props.alarmEntry?.accessible && props.alarmEntry?.project_id)
    : c.section ? auth.hasSection(c.key, c.section) : auth.hasMenu(c.key))

function hasAccess(key) {
  if (key === 'general_projects') return auth.canAccessGeneralProjects
  if (key === 'projects') return auth.canAccessProjectLedger
  if (key === 'market') return auth.canAccessKeyProjects
  if (key === 'tender_projects') return auth.hasMenu(key) || auth.hasMenu('competitor_projects')
  return auth.hasMenu(key)
}
const groups = computed(() => MENU_GROUPS.map(group => ({
  ...group,
  items: group.items
    .filter(item => !item.permissionOnly && canSeeMenu(item, hasAccess, auth.profile?.is_admin, auth.hasSection))
    .map(item => item.children ? { ...item, children: visibleChildren(item),
      path: !item.section || auth.hasSection(item.key, item.section) ? item.path : null } : item)
    .filter(item => item.path || item.children?.length),
})).filter(group => group.items.length))
const isAlarmActive = computed(() => route.name === 'operation-detail' && route.query.tab === 'arrears')
const isActive = (m) => {
  if (m.alarm) return false
  // 「一键报警欠费催收」标签页时只高亮该子菜单，其它菜单（含运营项目）不高亮（PRD 4.4 规则 4）
  if (isAlarmActive.value) return false
  // 有假子菜单的上级：只在精确进入原页面时高亮；子页面只高亮对应子菜单
  if (m.children && m.path !== '/') return route.path === m.path
  return m.path === '/' ? route.path === '/' : route.path === m.path || route.path.startsWith(m.path + '/')
}

// 只在当前用户已经获授权的菜单中搜索，支持按整个分组查找。
const searchable = computed(() => groups.value.reduce((n, group) => n + group.items.length, 0) > 8)
const displayed = computed(() => {
  const term = query.value.trim().toLowerCase()
  if (!term || !searchable.value) return groups.value
  const matches = label => label.toLowerCase().includes(term)
  return groups.value.map(group => {
    if (matches(group.title)) return group
    const items = group.items.flatMap(item => {
      if (matches(item.label)) return [item]
      const children = item.children?.filter(child => matches(child.label))
      return children?.length ? [{ ...item, children }] : []
    })
    return { ...group, items }
  }).filter(group => group.items.length)
})
watch(query, () => { nav.value.scrollTop = 0 })
onMounted(() => {
  if (props.mobile) nav.value.querySelector('.active')?.scrollIntoView({ block: 'nearest' })
})
</script>

<style scoped>
.side {
  width: var(--jc-sidebar-w); flex-shrink: 0; background: var(--jc-surface); border-right: 1px solid var(--jc-line);
  position: sticky; top: 0; height: 100vh; display: flex; flex-direction: column;
}
.brand-row { display: flex; align-items: center; justify-content: space-between; }
.side:not(.mobile) .brand-row { border-bottom: 1px solid var(--jc-line-2); padding-right: 12px; }
.brand { display: block; padding: 16px 18px 12px; text-decoration: none; }
nav { flex: 1; overflow-y: auto; padding: 8px 10px 16px; }
.gt { font-size: 11px; color: var(--jc-ink-4); letter-spacing: 0.12em; padding: 16px 10px 6px; }
.item {
  position: relative; display: flex; align-items: center; height: 36px; padding: 0 12px; border-radius: 6px;
  color: var(--jc-ink-2); font-size: 14px; text-decoration: none; transition: background 0.12s;
}
.item:hover { background: var(--jc-surface-2); text-decoration: none; }
.item .bar { position: absolute; left: 0; top: 9px; bottom: 9px; width: 2px; border-radius: 1px; background: transparent; }
.item.active { background: var(--jc-brand-50); color: var(--jc-brand); font-weight: 500; }
.item.active .bar { background: var(--jc-brand); }
/* 假子菜单：缩进、略矮、字号略小、颜色略浅（R7） */
.item.sub { padding-left: 26px; height: 30px; font-size: 13px; color: var(--jc-ink-3); }
.item.sub .bar { left: 12px; top: 7px; bottom: 7px; }
.item.sub:hover { background: var(--jc-surface-2); color: var(--jc-ink-2); }
.item.sub.active { background: var(--jc-brand-50); color: var(--jc-brand); font-weight: 500; }
.item.sub.active .bar { background: var(--jc-brand); }
.side-foot { padding: 12px 18px; border-top: 1px solid var(--jc-line-2); line-height: 1.7; }

.side.mobile {
  position: static; width: 100%; height: 100%; border: 0;
  padding: env(safe-area-inset-top) 0 env(safe-area-inset-bottom) env(safe-area-inset-left);
}
.mobile .brand-row { padding: 8px 8px 6px 18px; }
.mobile .brand { padding: 4px 0; }
.close {
  display: grid; place-items: center; width: 44px; height: 44px; background: none;
  border: 0; border-radius: 50%; cursor: pointer; color: var(--jc-ink-2);
}
.search { padding: 6px 16px 12px; }
.search :deep(.el-input__wrapper) {
  padding: 0 12px; border-radius: 10px; background: var(--jc-surface-2);
  --el-input-icon-color: var(--jc-ink-3); --el-input-placeholder-color: var(--jc-ink-3);
}
.search :deep(input) { height: 42px; font-size: 16px; }
.search :deep(input::placeholder) { font-size: 14px; }
.mobile nav {
  min-height: 0; padding: 4px 16px 16px; overscroll-behavior: contain;
  scroll-padding-block: 16px;
}
.mobile .group, .mobile .children {
  display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 8px;
}
.mobile .gt, .mobile .children, .mobile .home { grid-column: 1 / -1; }
.mobile .gt {
  display: flex; align-items: center; gap: 12px; padding: 18px 2px 3px;
  font-size: 13px; font-weight: 500; color: var(--jc-ink-3); letter-spacing: .04em;
}
.mobile .gt::after { content: ''; flex: 1; height: 1px; background: var(--jc-line-2); }
.mobile .children { order: 1; }
.mobile .children .gt { padding-top: 12px; }
.mobile .item {
  padding: 8px 12px; min-height: 46px; height: auto; border-radius: 8px;
  font-size: 15px; line-height: 1.4; color: var(--jc-ink); background: var(--jc-surface-2);
  overflow-wrap: anywhere;
}
.mobile .home { gap: 9px; }
.mobile .item.sub { font-size: 14px; }
.mobile .item.active { background: var(--jc-brand-50); color: var(--jc-brand); font-weight: 600; }
.mobile .item .bar { left: 0; top: 13px; bottom: 13px; width: 3px; border-radius: 2px; }
.mobile .item:active, .close:active { background: var(--jc-brand-100); }
.empty { margin: 32px 0; color: var(--jc-ink-2); text-align: center; }
.mobile .side-foot { padding: 2px 16px 10px; text-align: center; border: 0; }
.mobile .side-foot > :last-child { display: none; }
@media (max-width: 360px) {
  .mobile nav { padding-inline: 12px; }
  .mobile .item { padding-inline: 9px; font-size: 14px; }
}
@media (max-height: 480px) {
  .mobile .brand-row { padding-block: 0; }
  .search { padding-block: 0 6px; }
  .mobile .side-foot { display: none; }
}
</style>
