<template>
  <div class="shell">
    <el-drawer v-if="mobile" v-model="menuOpen" title="导航菜单" direction="ltr"
               size="min(356px, calc(100vw - 44px))" :with-header="false" append-to-body destroy-on-close
               id="workspace-menu" class="jc-menu-drawer" modal-class="jc-menu-overlay">
      <MainSidebar mobile :mode="mode" :alarm-entry="alarmEntry" @close="menuOpen = false">
        <div v-if="(syncModule && canSync) || assistant.available" class="menu-tools">
          <button v-if="canOrganize" type="button" class="menu-organizer" @click="openOrganizer">
            <el-icon :size="17"><MagicStick /></el-icon>{{ organizerLabel }}
            <span v-if="pendingCount">{{ pendingCount }}</span>
          </button>
          <router-link v-if="syncModule && canSync" :to="syncTarget" @click="menuOpen = false">
            <el-icon :size="18"><Connection /></el-icon>模块同步管理
          </router-link>
          <button v-if="assistant.available" type="button" @click="assistant.open()">
            <el-icon :size="17"><FullScreen /></el-icon>全屏小聚
          </button>
        </div>
      </MainSidebar>
    </el-drawer>
    <MainSidebar v-else v-show="!sidebarHidden" id="workspace-sidebar" :mode="mode" :alarm-entry="alarmEntry" />

    <div class="main" :class="{ 'sidebar-hidden': !mobile && sidebarHidden }">
      <header class="top jc-noprint">
        <Teleport v-if="!mobile" to="#sidebar-toggle-slot" :disabled="sidebarHidden" defer>
          <button ref="sidebarToggle" type="button" class="sidebar-toggle" aria-controls="workspace-sidebar"
            :aria-expanded="!sidebarHidden" :aria-label="toggleLabel" :title="toggleLabel" @click="toggleSidebar">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
              <rect x="2.5" y="3.75" width="19" height="16.5" rx="3.5" />
              <path d="M9 4v16" />
            </svg>
          </button>
        </Teleport>
        <button v-if="mobile" type="button" class="menu-trigger" aria-haspopup="dialog" aria-controls="workspace-menu"
                :aria-expanded="menuOpen" :aria-label="'打开导航菜单，当前页面' + route.meta.title" @click="menuOpen = true">
          <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true">
            <path d="M3 5.5h18M3 12h18M3 18.5h18" />
          </svg>
          <span>{{ route.meta.title }}</span>
        </button>
        <div v-else class="crumb">
          <span class="jc-muted">{{ profile?.dept_name }}</span>
          <span class="sep">/</span>
          <span>{{ route.meta.title }}</span>
        </div>
        <div class="jc-spacer" />
        <span class="jc-muted jc-small today">{{ today }}</span>
        <button v-if="canOrganize" type="button" class="organizer-entry" :aria-label="organizerLabel"
          :title="pendingCount ? organizerLabel + ' · ' + pendingCount + ' 项待核对' : organizerLabel" @click="openOrganizer">
          <el-icon><MagicStick /></el-icon>
          <span>{{ organizerLabel }}</span>
          <b v-if="pendingCount" aria-hidden="true">{{ pendingCount > 99 ? '99+' : pendingCount }}</b>
        </button>
        <WecomImport v-if="enabled && canSync" :key="profile?.permission_revision" v-slot="{ open }" destination="sync"
          @connected="personal?.begin()" @blocked="personal?.reset()" @imported="personal?.track($event)"
          @visible="personal?.setPicker($event)" @records="personal?.showRecords()">
          <button type="button" class="sync-entry" aria-label="企微同步" @click="open">
            <el-icon><Connection /></el-icon><span>企微同步</span>
          </button>
        </WecomImport>
        <el-button v-if="!mobile" text class="password-entry" @click="router.push('/account')">修改密码</el-button>
        <div v-if="assistant.available" class="xj-entry-group">
          <button
            type="button"
            class="xj-copilot-btn"
            title="呼出右侧小聚智能副驾（Alt+J · 支持语音与画图）"
            @click="assistant.openDrawer()"
          >
            <JcLogo :size="mobile ? 11 : 14" :with-text="false" aria-hidden="true" />
            <span>小聚副驾</span>
          </button>
          <button
            v-if="!mobile" type="button"
            class="assistant-entry xj-full-btn"
            title="进入全屏小聚工作台"
            @click="assistant.open()"
          >
            小聚
          </button>
        </div>
        <el-popover ref="notificationPopover" placement="bottom-end" width="min(360px, calc(100vw - 24px))"
                    trigger="click" @show="loadNotify">
          <template #reference>
            <button class="icon-btn" aria-label="消息通知">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">
                <path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9" /><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
              </svg>
              <i v-if="unread" class="badge jc-num">{{ unread > 99 ? '99+' : unread }}</i>
            </button>
          </template>
          <div class="np">
            <div class="jc-row between np-hd">
              <b>消息通知</b>
              <el-button link size="small" @click="readAll">全部已读</el-button>
            </div>
            <div v-if="!notices.length" class="jc-muted np-empty">暂无消息</div>
            <div v-for="n in notices" :key="n.id" class="np-item" :class="{ unread: !n.read }" @click="openNotice(n)">
              <div class="jc-row between"><b class="jc-ellipsis">{{ n.title }}</b><span class="jc-muted jc-small">{{ fromNow(n.created_at) }}</span></div>
              <div class="jc-muted jc-small np-c">{{ n.content }}</div>
            </div>
            <router-link to="/notifications" class="np-more" @click="notificationPopover.hide()">查看全部</router-link>
          </div>
        </el-popover>
        <el-dropdown trigger="click" popper-class="account-popover" @command="onCmd">
          <div class="me" aria-label="个人菜单">
            <span class="avatar">{{ profile?.name?.slice(-2) }}</span>
            <div class="me-t">
              <b>{{ profile?.name }}</b>
              <small class="jc-muted">{{ profile?.roles?.map((r) => r.name).join(' / ') }}</small>
            </div>
          </div>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="account">个人中心</el-dropdown-item>
              <el-dropdown-item v-if="syncModule && canSync" command="module-sync">模块同步管理</el-dropdown-item>
              <el-dropdown-item v-if="auth.hasMenu('mcp')" command="workbuddy">WorkBuddy 接入</el-dropdown-item>
              <el-dropdown-item divided command="logout">退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </header>
      <PersonalSync v-if="enabled && canSync" :key="profile?.permission_revision" ref="personal" />
      <Organizer v-if="canOrganize" :key="'organizer-' + profile?.permission_revision" ref="organizer" :module-key="syncModule" />
      <main class="content">
        <RecordRouteOutlet />
      </main>
    </div>
    <XiaojuDrawer v-if="assistant.available" :key="profile?.permission_revision" />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'
import { Connection, FullScreen, MagicStick } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { useMediaQuery } from '@/composables/useMediaQuery'
import MainSidebar from './MainSidebar.vue'
import { fromNow } from '@/utils/format'
import { useAssistant } from '@/store/assistant'
import RecordRouteOutlet from '@/components/records/RecordRouteOutlet.vue'
import WecomImport from '@/components/WecomImport.vue'
import Organizer from '@/components/organizer/Organizer.vue'
import PersonalSync from '@/components/PersonalSync.vue'
import XiaojuDrawer from '@/components/XiaojuDrawer.vue'

const route = useRoute()
const router = useRouter()
const mobile = useMediaQuery('(max-width: 900px)')
const menuOpen = ref(false)
const notificationPopover = ref(null)
watch([mobile, () => route.fullPath], () => {
  menuOpen.value = false
  notificationPopover.value?.hide()
})
const auth = useAuth()
const sidebarHidden = ref(false)
const sidebarToggle = ref(null)
const toggleLabel = computed(() => sidebarHidden.value ? '显示侧边栏' : '隐藏侧边栏')
const sidebarKey = computed(() => auth.profile?.id ? 'jc_sidebar_hidden:' + auth.profile.id : '')
watch(sidebarKey, key => {
  try { sidebarHidden.value = !!key && localStorage.getItem(key) === '1' }
  catch { sidebarHidden.value = false }
}, { immediate: true })

async function toggleSidebar() {
  sidebarHidden.value = !sidebarHidden.value
  try {
    if (sidebarKey.value) localStorage.setItem(sidebarKey.value, sidebarHidden.value ? '1' : '0')
  } catch { /* 禁用本地存储时，仍可在当前页面切换。 */ }
  await nextTick()
  sidebarToggle.value?.focus({ preventScroll: true })
}

const syncModule = computed(() => {
  if (route.name === 'wecom-sync') return ''
  if (route.name === 'tender-projects') {
    return route.query.view === 'competitors' || !auth.hasMenu('tender_projects') ? 'competitor_projects' : 'tender_projects'
  }
  if (route.name === 'approvals') return 'approvals'
  if (route.meta.workbookView === 'collections') return 'collections'
  if (route.meta.keyProjects) return 'market'
  return route.meta.menu || ''
})
const syncTarget = computed(() => ({ name: 'wecom-sync', params: { module: syncModule.value } }))
const assistant = useAssistant()
const canSync = computed(() => auth.hasSection('workspace', 'wecom_sync'))
const canOrganize = computed(() => assistant.available && auth.hasSection('workspace', 'organizer'))
const profile = computed(() => auth.profile)
const enabled = computed(() => profile.value && profile.value.workbench_enabled !== false)
const personal = ref()
const organizer = ref()
const organizerLabel = computed(() => route.name === 'hr' && auth.hasSection('hr','vehicles') ? '小聚整理中心' : '小聚整理')
const pendingCount = computed(() => organizer.value?.pending || 0)
function openOrganizer() {
  menuOpen.value = false
  notificationPopover.value?.hide()
  organizer.value?.open()
}
const mode = ref('')
const unread = ref(0)
const notices = ref([])
const W = ['日', '一', '二', '三', '四', '五', '六']
const today = dayjs().format('YYYY年M月D日') + ' 星期' + W[dayjs().day()]

// 「一键报警欠费催收」入口：页面框架加载时询问后端能否查看与项目编号（D1）；
// 能查看才显示入口，调用失败不显示、不影响其它菜单（技术方案 6.1）
const alarmEntry = ref(null)
async function loadAlarmEntry() {
  if (!auth.hasSection('service', 'tickets')) { alarmEntry.value = null; return }
  try { alarmEntry.value = await api.get('/cs-workbench/alarm-entry', null, { silent: true }) }
  catch { alarmEntry.value = null }
}

async function pollUnread() {
  try {
    const r = await api.get('/notifications', { page_size: 1 }, { silent: true })
    unread.value = r.unread
  } catch { /* ignore */ }
}
async function loadNotify() {
  const r = await api.get('/notifications', { page_size: 8 })
  notices.value = r.items
  unread.value = r.unread
}
async function readAll() {
  await api.post('/notifications/read', {})
  await loadNotify()
}
async function openNotice(n) {
  if (!n.read) await api.post('/notifications/read', { ids: [n.id] })
  pollUnread()
  if (n.link) router.push(n.link)
}
async function onCmd(c) {
  if (c === 'module-sync' && syncModule.value) return router.push(syncTarget.value)
  if (c === 'logout') {
    await auth.logout()
    router.replace('/login')
  } else router.push('/' + c)
}

function onGlobalKey(e) {
  if (!menuOpen.value && e.altKey && e.key.toLowerCase() === 'j' && assistant.available) {
    e.preventDefault()
    assistant.drawerOpen = !assistant.drawerOpen
  }
}
let timer
onMounted(async () => {
  window.addEventListener('keydown', onGlobalKey)
  pollUnread()
  loadAlarmEntry()
  timer = setInterval(pollUnread, 60000)
  try {
    const health = await fetch('/health').then(response => response.json())
    mode.value = health.env === 'prod' ? 'business' : health.mode
  } catch { /* 数据来源见各模块 */ }
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onGlobalKey)
  clearInterval(timer)
})
</script>

<style scoped>
.shell { display: flex; min-height: 100vh; }
.main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.main.sidebar-hidden { --jc-page-max: 100%; }
.sidebar-toggle {
  display: grid; place-items: center; flex: none; width: 36px; height: 36px;
  border: 0; border-radius: 7px; background: transparent; padding: 0;
  color: var(--jc-ink-3); cursor: pointer; -webkit-tap-highlight-color: transparent;
}
.sidebar-toggle:focus { outline: none; }
.sidebar-toggle:hover { color: var(--jc-ink); background: var(--jc-surface-2); }
.sidebar-toggle:focus-visible { color: var(--jc-ink); background: var(--jc-line); }
.top > .sidebar-toggle { margin-left: -8px; }
.top {
  height: var(--jc-header-h); display: flex; align-items: center; gap: 16px;
  /* 左右内边距跟随 .jc-page 内容列：宽屏时内容居中于 1600px，顶栏同步内缩，面包屑与页面标题左边缘保持对齐 */
  padding: 0 max(var(--jc-page-pad), calc((100% - var(--jc-page-max)) / 2 + var(--jc-page-pad)));
  background: rgba(246, 244, 239, 0.92); backdrop-filter: saturate(1.2) blur(6px);
  border-bottom: 1px solid var(--jc-line); position: sticky; top: 0; z-index: 20;
}
.crumb { font-size: 13px; }
.sep { margin: 0 8px; color: var(--jc-ink-4); }
.icon-btn { position: relative; border: 0; background: transparent; color: var(--jc-ink-2); cursor: pointer; padding: 6px; border-radius: 6px; display: flex; }
.icon-btn:hover { background: var(--jc-surface); }
.xj-entry-group {
  display: inline-flex; align-items: center; border-radius: 999px; overflow: hidden;
  border: 1px solid color-mix(in srgb, var(--jc-brand) 30%, var(--jc-line));
  box-shadow: 0 2px 8px rgba(27, 50, 117, .16);
}
.xj-copilot-btn {
  display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 11px 0 12px;
  border: 0; background: #fff; color: var(--jc-brand);
  font: inherit; font-size: 12.5px; font-weight: 500; cursor: pointer; transition: opacity .15s;
}
.xj-copilot-btn:hover { opacity: .92; }
.xj-full-btn {
  height: 32px; padding: 0 11px; border: 0; border-left: 1px solid rgba(255, 255, 255, .24);
  background: var(--jc-brand); color: #fff; font: inherit; font-size: 12.5px; font-weight: 500; cursor: pointer;
}
.xj-full-btn:hover { background: #28488b; }
.badge { position: absolute; top: 0; right: -4px; min-width: 16px; height: 16px; padding: 0 4px; border-radius: 8px; background: var(--jc-down); color: #fff; font-size: 10px; font-style: normal; line-height: 16px; text-align: center; }
.me { display: flex; align-items: center; gap: 10px; cursor: pointer; }
.avatar { width: 32px; height: 32px; border-radius: 50%; background: var(--jc-brand); color: #fff; display: flex; align-items: center; justify-content: center; font-size: 12px; }
.me-t { display: flex; flex-direction: column; line-height: 1.2; max-width: 180px; }
.me-t b { font-size: 13px; font-weight: 500; }
.me-t small { font-size: 11px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.content { flex: 1; min-width: 0; }

.np-hd { padding-bottom: 8px; border-bottom: 1px solid var(--jc-line-2); }
.np-empty { padding: 24px 0; text-align: center; }
.np-item { padding: 10px 4px; border-bottom: 1px solid var(--jc-line-2); cursor: pointer; }
.np-item:hover { background: var(--jc-surface-2); }
.np-item.unread b::before { content: ''; display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--jc-down); margin-right: 6px; vertical-align: 2px; }
.np-item b { font-size: 13px; font-weight: 500; max-width: 240px; }
.np-c { margin-top: 4px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; white-space: pre-line; }
.np-more { display: block; text-align: center; padding-top: 10px; font-size: 13px; }

/* 侧栏由 Element Plus 处理遮罩、滚动锁和键盘焦点。 */
:global(.el-overlay.jc-menu-overlay) {
  background: rgba(16, 24, 44, .38); --el-transition-duration: .22s;
}
:global(.jc-menu-drawer.el-drawer) {
  --el-drawer-padding-primary: 0; border-radius: 0 16px 16px 0; overflow: hidden;
  box-shadow: 6px 0 32px rgba(18, 26, 54, .12);
}
@media (prefers-reduced-motion: reduce) {
  :global(.el-overlay.jc-menu-overlay) { --el-transition-duration: 0s; }
}
.menu-tools { display: flex; border-top: 1px solid var(--jc-line-2); padding: 6px 10px 0; }
.menu-tools > * {
  display: flex; gap: 7px; justify-content: center; align-items: center; flex: 1;
  padding: 0; min-height: 44px; color: var(--jc-brand); font: inherit; font-weight: 500;
  border: 0; border-radius: 8px; background: none; cursor: pointer; text-decoration: none;
}
.menu-tools > :active { background: var(--jc-brand-50); }
.menu-trigger {
  display: flex; align-items: center; gap: 10px; min-width: 0; min-height: 44px;
  font: inherit; font-size: 17px; font-weight: 600; text-align: left; color: var(--jc-ink);
  padding: 0 8px; border: 0; border-radius: 9px; background: none; cursor: pointer;
}
.menu-trigger svg { flex: none; color: var(--jc-brand); }
.menu-trigger span {
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
  line-height: 1.25; overflow: hidden; text-wrap: balance;
}
.menu-trigger:active { background: var(--jc-brand-50); }
@media (max-width: 1240px) {
  .today { display: none; }
  .top { gap: 8px; padding-inline: 16px; }
  .top .el-button + .el-button { margin-left: 0; }
  .crumb { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .xj-entry-group, .icon-btn { flex-shrink: 0; }
}
@media (max-width: 1100px) {
  .me-t { display: none; }
}
@media (max-width: 900px) {
  .top { gap: 4px; padding-inline: 6px 8px; background: rgba(255,255,255,.96); }
  .xj-entry-group { border: 0; border-radius: 0; box-shadow: none; }
  .xj-copilot-btn {
    position: relative; isolation: isolate; height: 44px; background: transparent; gap: 5px;
    font-size: 13px; font-weight: 600; padding-inline: 11px;
  }
  .xj-copilot-btn::before {
    position: absolute; inset: 5px 0; z-index: -1; content: ''; background: var(--jc-brand-50); border-radius: 20px;
  }
  .xj-copilot-btn:active::before { background: var(--jc-brand-100); }
  .top .icon-btn, .me {
    flex: none; width: 44px; height: 44px; justify-content: center; align-items: center;
  }
  .icon-btn svg { height: 22px; width: 22px; }
  .icon-btn:has(.badge) svg { transform: translate(-2px, 2px); }
  .badge { top: 0; right: -3px; box-shadow: 0 0 0 1.5px white; }
  :global(.account-popover .el-dropdown-menu__item) { min-height: 44px; }
  .np {
    max-height: calc(100vh - 112px); max-height: calc(100dvh - 112px);
    overflow-y: auto; overscroll-behavior: contain;
  }
  .np-hd { position: sticky; top: 0; background: white; }
  .np-hd .el-button { min-height: 36px; }
  .np-item .jc-small { flex-shrink: 0; }
  .np-c { overflow-wrap: anywhere; }
  .np-more { padding-block: 14px; }
}
@media (max-width: 374px) {
  .menu-trigger { gap: 7px; font-size: 16px; }
  .xj-copilot-btn .jc-logo { display: none; }
}
.sync-entry { display:inline-flex; align-items:center; flex:none; gap:5px; padding:0 8px; min-height:36px; border:0; border-radius:8px; background:none; color:var(--jc-brand); font:inherit; font-weight:500; cursor:pointer; }
.sync-entry:hover,.sync-entry:focus-visible { background:var(--jc-brand-50); }
.sync-entry .el-icon { font-size:16px; }
@media(max-width:900px) {
  .sync-entry { padding-inline:5px; min-height:44px; font-size:13px; }
}
@media(max-width:500px) {
  .sync-entry .el-icon,.xj-copilot-btn .jc-logo { display:none; }
  .xj-copilot-btn { padding-inline:8px; }
  .menu-trigger { font-size:14px; gap:4px; padding-inline:4px; }
}
@media(max-width:360px) {
  .top { gap:2px; padding-inline:4px; }
  .top .icon-btn, .me { width:36px; }
  .xj-copilot-btn { padding-inline:5px; font-size:12px; }
  .sync-entry { padding-inline:4px; font-size:12px; }
}
.organizer-entry {
  position:relative; display:inline-flex; align-items:center; gap:5px; flex:none; padding:0 8px; min-height:36px;
  border:0; border-radius:8px; background:none; color:var(--jc-brand); font:inherit; font-weight:500; cursor:pointer;
}
.organizer-entry:hover,.organizer-entry:focus-visible { background:var(--jc-brand-50); }
.organizer-entry .el-icon { font-size:17px; }
.organizer-entry b { min-width:18px; padding:1px 5px; border-radius:10px; font-size:11px; line-height:16px; color:white; background:#ad5b22; font-weight:550; }
.menu-tools > * { flex-direction:column; gap:3px; min-width:0; font-size:12px; white-space:nowrap; }
.menu-tools .menu-organizer { position:relative; }
.menu-organizer span { position:absolute; top:0; left:calc(50% + 8px); color:#97541c; font-size:10px; }
@media (max-width:1350px) { .today { display:none; } }
@media (max-width:1220px) { .top .password-entry { display:none; } }
@media (max-width:900px) { .organizer-entry { padding:0 5px; min-height:44px; font-size:13px; } }
@media (max-width:630px) {
  .organizer-entry { width:38px; justify-content:center; }
  .organizer-entry span { display:none; }
  .organizer-entry .el-icon { font-size:20px; }
  .organizer-entry b { position:absolute; top:0; right:-1px; font-size:10px; min-width:15px; padding:0 3px; line-height:15px; }
  .menu-trigger { padding-inline:3px; gap:4px; font-size:14px; }
}
@media (max-width:402px) {
  .top { gap:2px; padding-inline:4px; }
  .top .icon-btn,.me { width:36px; }
  .organizer-entry { width:34px; }
  .xj-copilot-btn,.sync-entry { padding-inline:4px; font-size:12px; }
}
</style>
