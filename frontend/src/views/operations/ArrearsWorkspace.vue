<template>
  <div class="jc-page jc-arrears-scope" v-loading="state.ui.loading">
    <el-empty v-if="!auth.hasMenu('operations') || state.ui.forbidden" description="当前账号无权查看欠款维护" :image-size="90" />
    <template v-else>
      <div v-if="state.ui.lastError" class="jc-ar-error-bar">
        <span>{{ state.ui.lastError }}</span>
        <span v-if="statusHint" class="jc-ar-muted">最近检查错误：{{ statusHint }}</span>
        <el-button size="small" @click="refreshCurrentPage(false)">重试</el-button>
        <el-button v-if="state.source.canManage && state.taskId && state.page !== 'F'" size="small" @click="runCheck">检查表格更新</el-button>
      </div>
      <ArrearsOverview v-if="state.page === 'A'" @navigate="onNavigate" />
      <ArrearsLedgerPage v-else-if="state.page === 'B' || state.page === 'C' || state.page === 'D'"
                         :op="ledgerOp" :page="state.page" @navigate="onNavigate" />
      <ArrearsTasks v-else-if="state.page === 'E'" :op="state.op" @navigate="onNavigate" />
      <ArrearsSheetPicker v-else-if="state.page === 'G'" :op="state.op" :task-id="state.taskId" @navigate="onNavigate" />
      <ArrearsSheetView v-else-if="state.page === 'F'" :op="state.op" :task-id="state.taskId"
                        :sheet-index="state.sheetIndex" @navigate="onNavigate" />
    </template>
  </div>
</template>

<script setup>
import { computed, provide, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { useAuth } from '@/store/auth'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import {
  arrearsApi, state, ledgerParams, resetDraftPair, prefixOf, arrearsAmountColumn,
} from './arrears/useArrears'
import ArrearsOverview from './arrears/ArrearsOverview.vue'
import ArrearsLedgerPage from './arrears/ArrearsLedgerPage.vue'
import ArrearsTasks from './arrears/ArrearsTasks.vue'
import ArrearsSheetPicker from './arrears/ArrearsSheetPicker.vue'
import ArrearsSheetView from './arrears/ArrearsSheetView.vue'
import './arrears/arrears.css'

const props = defineProps({
  project: { type: Object, default: () => ({}) },
  active: { type: Boolean, default: false },
})
const route = useRoute(), router = useRouter(), auth = useAuth()
const PAGES = ['A', 'B', 'C', 'D', 'E', 'G', 'F']
const FALLBACK = { A: 'A', B: 'A', C: 'A', D: 'A', E: 'A', G: 'E', F: 'G' }
const ledgerOp = computed(() => (state.page === 'C' ? 'telecom' : state.page === 'D' ? 'mobile' : 'all'))

// 显式导航栈：F → G → E → A 逐级返回，不依赖浏览器后退。
const stack = []
let applyingQuery = false
let initialized = false
let moduleTaskId = null

/** 读取欠费概况数据源目录状态（配置 / 期次清单 / 刷新时间），只读、静默。 */
async function loadSource(silent = true) {
  const section = state.source
  if (markLoadingSafe(silent)) section.loading = true
  try {
    const payload = await arrearsApi.ledgerSource()
    section.configured = !!payload.configured
    section.canManage = !!payload.can_manage
    section.directory = payload.directory || ''
    section.keywords = payload.keywords || ''
    section.sheetName = payload.sheet_name || '全量'
    section.enabled = !!payload.enabled
    section.files = payload.files || []
    section.activePeriod = payload.active_period || ''
    section.activeFileName = payload.active_file_name || ''
    section.checkedAt = payload.checked_at || ''
    section.syncedAt = payload.synced_at || ''
    section.lastError = payload.last_error || ''
    section.summary = payload.summary || {}
  } catch {
    section.canManage = false
  } finally {
    section.loading = false
  }
}

function markLoadingSafe(silent) { return !silent }

/** 手动刷新：整份覆盖只读快照；可指定 file_id 查看目录内某一历史期次。 */
async function refreshLedger(fileId = '') {
  const section = state.source
  if (section.busy) return
  section.busy = true
  try {
    await arrearsApi.refreshLedger(fileId)
    section.lastError = ''
    await loadSource(true)
    await refreshCurrentPage(false)
    ElMessage.success('欠费台账已刷新')
  } catch (err) {
    section.lastError = err?.message || '刷新失败'
    ElMessage.error(section.lastError)
  } finally {
    section.busy = false
  }
}

/** 保存微盘目录配置（人工改配置，后端写审计）。 */
async function saveLedgerSource(body) {
  await arrearsApi.saveLedgerSource(body)
  await loadSource(true)
  ElMessage.success('欠费概况数据来源已保存')
}

/** A/B/C/D/E 页没有 taskId，取任一业务的首个任务读取模块级同步状态（只读、静默）。 */
async function ensureModuleStatus() {
  if (state.taskId) return
  if (!moduleTaskId) {
    for (const op of ['telecom', 'mobile']) {
      try {
        const payload = await arrearsApi.tasks(op, true)
        moduleTaskId = payload.items?.[0]?.id || null
        if (moduleTaskId) break
      } catch { /* 继续尝试另一个业务 */ }
    }
  }
  if (!moduleTaskId) { state.ui.status = null; return }
  try {
    state.ui.status = await arrearsApi.status(moduleTaskId, true)
  } catch {
    state.ui.status = null
  }
}

function snapshot() {
  return { page: state.page, op: state.op, taskId: state.taskId, sheetIndex: state.sheetIndex }
}

function syncQuery() {
  applyingQuery = true
  const query = {
    ...route.query,
    ar_page: state.page,
    ar_op: state.op || '',
    ar_task: state.taskId || '',
    ar_sheet: state.sheetIndex === null || state.sheetIndex === undefined ? '' : String(state.sheetIndex),
  }
  Promise.resolve(router.replace({ query })).finally(() => { applyingQuery = false })
}

/** 仅在「用户导航到新页 / 刷新恢复」时初始化该页筛选，30s 自动刷新绝不调用。 */
function prepareForPage(page) {
  if (page === 'B' || page === 'C' || page === 'D') {
    resetDraftPair(state.ledger)
    state.ledger.page = 1
    // 进入明细页即恢复默认排序：按「应补缴金额」降序，表头状态随之匹配。
    state.ledger.sortKey = 'amount'
    state.ledger.sortDir = 'desc'
    state.ledger.items = []
    state.ledger.total = 0
    state.ledger.amountTotal = '0'
  } else if (page === 'E') {
    state.tasks.items = []
  } else if (page === 'G') {
    state.sheets.items = []
    state.sheets.taskTitle = ''
  } else if (page === 'F') {
    state.sheet.draft = { keyword: '', county: '', collectStatus: '' }
    state.sheet.submitted = { keyword: '', county: '', collectStatus: '' }
    state.sheet.sortKey = ''
    state.sheet.sortDir = ''
    // 动态表头要等请求回来才知道「欠费金额」列在哪，标记后于 refreshCurrentPage 落地默认降序。
    state.sheet.pendingDefaultSort = true
    state.sheet.columns = []
    state.sheet.rows = []
  }
}

/**
 * 只读重载：参数恒取「已提交条件」submitted + 当前 sortKey/sortDir/page，
 * 绝不重置 submitted / sortKey / sortDir / page，也绝不发筛选请求。
 * silent=true 时静默（后台轮询），只替换数据数组，不重建子组件。
 */
async function refreshCurrentPage(silent = false) {
  if (!props.active || state.ui.forbidden) return
  const markLoading = !silent
  if (markLoading) state.ui.loading = true
  try {
    const page = state.page
    if (page === 'A') {
      if (markLoading) state.overview.loading = true
      const payload = await arrearsApi.overview(silent)
      state.overview.data = payload
      state.overview.error = ''
      await loadSource(silent)
    } else if (page === 'B' || page === 'C' || page === 'D') {
      const section = state.ledger
      if (markLoading) section.loading = true
      if (!section.options.regions.length && !section.options.statuses.length) {
        try { section.options = await arrearsApi.options(silent) } catch { /* 下拉保持空，全部可用 */ }
      }
      const payload = await arrearsApi.ledger(ledgerParams(section, ledgerOp.value), silent)
      section.items = payload.items || []
      section.total = payload.total || 0
      section.amountTotal = payload.amount_total ?? '0'
      section.numericColumns = payload.numeric_columns || []
      section.columns = payload.columns || []
      section.error = ''
    } else if (page === 'E') {
      if (markLoading) state.tasks.loading = true
      const payload = await arrearsApi.tasks(state.op, silent)
      state.tasks.items = payload.items || []
      state.tasks.error = ''
    } else if (page === 'G') {
      if (markLoading) state.sheets.loading = true
      const payload = await arrearsApi.sheets(state.taskId, state.op, silent)
      state.sheets.taskTitle = payload.task_title || ''
      state.sheets.items = payload.sheets || []
      state.sheets.error = ''
    } else if (page === 'F') {
      const section = state.sheet
      if (markLoading) section.loading = true
      const payload = await arrearsApi.sheet(state.taskId, state.sheetIndex, state.op,
        section.submitted.keyword || '', silent)
      section.taskTitle = payload.task_title || ''
      section.sheetName = payload.sheet_name || ''
      section.columns = payload.columns || []
      section.rows = payload.rows || []
      // 仅在首次进入 / 刷新恢复时套用默认「欠费金额」降序；后台 30s 刷新绝不重置用户排序。
      if (section.pendingDefaultSort) {
        const target = arrearsAmountColumn(section.columns)
        section.sortKey = target ? target.key : ''
        section.sortDir = target ? 'desc' : ''
        section.pendingDefaultSort = false
      }
      section.error = ''
    }
    state.ui.lastError = ''
    state.ui.forbidden = false
  } catch (err) {
    if (err?.code === 40301) state.ui.forbidden = true
    else state.ui.lastError = err?.message || '加载失败，请重试'
  } finally {
    state.ui.loading = false
    state.overview.loading = false
    state.ledger.loading = false
    state.tasks.loading = false
    state.sheets.loading = false
    state.sheet.loading = false
    if (state.taskId) {
      try { state.ui.status = await arrearsApi.status(state.taskId, true) } catch { state.ui.status = null }
    } else if (!silent) {
      await ensureModuleStatus()
    }
  }
}

async function runCheck(taskId = state.taskId) {
  if (!taskId || !state.source.canManage) return
  try {
    await arrearsApi.check(taskId)
    state.ui.lastError = ''
  } catch (err) {
    state.ui.lastError = err?.message || '检查表格更新失败'
  }
  await refreshCurrentPage(false)
}

/** 前进导航：op 强制从 state.op 继承，任何跳转都不得置空。 */
function navigate(page, patch = {}) {
  if (!PAGES.includes(page)) return
  stack.push(snapshot())
  Object.assign(state, {
    page,
    op: patch.op !== undefined ? patch.op : state.op,
    taskId: patch.taskId !== undefined ? patch.taskId : state.taskId,
    sheetIndex: patch.sheetIndex !== undefined ? patch.sheetIndex : state.sheetIndex,
  })
  prepareForPage(page)
  syncQuery()
  refreshCurrentPage(false)
}

/** 逐级返回：优先弹栈；刷新后栈为空时按 F→G→E→A 层级回退一级。 */
function back() {
  const previous = stack.pop()
  if (previous) {
    Object.assign(state, previous, { op: previous.op || state.op })
  } else {
    Object.assign(state, { page: FALLBACK[state.page] || 'A' })
  }
  syncQuery()
  refreshCurrentPage(false)
}

function onNavigate(payload) {
  navigate(payload.page, payload)
}

const statusHint = computed(() => state.ui.status?.last_error || '')

provide('arrearsWorkspace', {
  state, back, navigate, refresh: () => refreshCurrentPage(false),
  reload: () => refreshCurrentPage(true), runCheck, prefixOf,
  loadSource, refreshLedger, saveLedgerSource,
  auth, props,
})

// route.query 同步（键统一 ar_ 前缀，与 OperationDetail 的 task/digest 零冲突）+ 刷新恢复。
watch(() => route.query, query => {
  if (applyingQuery) return
  const page = PAGES.includes(String(query.ar_page)) ? String(query.ar_page) : 'A'
  const op = String(query.ar_op || '')
  const taskId = /^[1-9]\d*$/.test(String(query.ar_task)) ? Number(query.ar_task) : null
  const sheetIndex = /^\d+$/.test(String(query.ar_sheet)) ? Number(query.ar_sheet) : null
  if (initialized && page === state.page && op === state.op && taskId === state.taskId && sheetIndex === state.sheetIndex) return
  state.page = page
  state.op = op
  state.taskId = taskId
  state.sheetIndex = sheetIndex
  stack.length = 0
  prepareForPage(page)
  initialized = true
  if (page !== "A") loadSource(true)
  refreshCurrentPage(false)
}, { immediate: true, deep: true })

watch(() => props.active, active => { if (active && initialized) refreshCurrentPage(true) })

useBusinessRefresh(() => refreshCurrentPage(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active })
</script>
