<template>
  <div class="jc-page technical-orders" :class="{ 'engineer-workspace': engineerMode }">
    <header class="orders-header">
      <div>
        <h1>{{ engineerMode ? '技术工程师工单' : '技术部工单' }}</h1>
        <div v-if="engineerMode" class="orders-source">
          <span class="source-provider"><i aria-hidden="true" />运营项目 · 重点项目 · 一般项目</span>
          <span>按负责人汇总</span>
        </div>
        <div v-else class="orders-source">
          <span class="source-provider"><i aria-hidden="true" />{{ report?.source_mode === 'mock' ? '企业微信审批 · 联调数据' : '企业微信 · 项目工单审批' }}</span>
          <span v-if="report?.lead_name">牵头人 {{ report.lead_name }}</span>
          <span v-if="report?.last_synced_at">最近同步 {{ orderTime(report.last_synced_at) }}</span>
          <span v-if="report">每 2 小时自动刷新</span>
        </div>
      </div>
      <div class="orders-toolbar">
        <el-select v-if="canViewTeam" v-model="scope" aria-label="统计范围" class="scope-control" @change="reloadScope">
          <el-option label="售后工程师工单" value="after_sales" />
          <el-option label="技术工程师工单" value="engineers" />
          <el-option label="技术服务部工单" value="department" />
          <el-option v-if="canViewAll" label="全部项目工单" value="all" />
        </el-select>
        <el-select v-if="afterSalesMode" v-model="submitter" clearable filterable value-key="id" class="submitter-control"
                   :empty-values="[null, undefined]" :value-on-clear="null"
                   aria-label="提单人" placeholder="全部提单人" @change="changeSubmitter">
          <el-option v-for="person in submitterOptions" :key="person.id" :label="person.label" :value="person" />
        </el-select>
        <el-date-picker v-model="month" type="month" format="YYYY 年 MM 月" value-format="YYYY-MM"
                        aria-label="统计月份" :clearable="false" class="month-control" @change="reloadScope" />
        <el-button :icon="Refresh" :loading="loading" class="refresh-orders" aria-label="刷新统计" @click="load()">
          <span class="refresh-label">刷新统计</span>
        </el-button>
      </div>
    </header>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" />
    <TechnicalEngineerOrders v-if="engineerMode" :report="engineerReport" :loading="loading"
                              @updated="load()" />
    <template v-else>
    <TechnicalOrderOverview :report="report" :loading="loading && !report" @inspect="inspect" @matrix="matrixOpen = true" />
    <TechnicalOrderTeam v-if="report?.after_sales" :summary="report.after_sales" @inspect="inspect" />

    <section ref="details" class="jc-card orders-detail" aria-labelledby="order-details-title">
      <header class="detail-header">
        <div class="detail-heading">
          <h2 id="order-details-title">工单明细</h2>
          <span v-if="detailReport" class="result-count">共 <b>{{ detailReport.total }}</b> 张</span>
        </div>
        <el-popover placement="bottom-end" :width="326" trigger="click">
          <template #reference><el-button link type="primary" :icon="InfoFilled">统计口径</el-button></template>
          <ul class="rules">
            <li>工单按审批编号去重，归到表单负责人。趋势按北京时间归日，提交与完成分别使用对应审批节点。</li>
            <li>待处理为本月提交且待接单或处理中的工单，审批节点时间不完整的工单归入待核对。</li>
            <li>从提交到办理或负责人转交，累计 3 小时内为按时响应。每日 18:00 至次日 08:30 暂停响应计时。</li>
            <li>从接单到完成节点同意，24 小时内为按时完成。完成率的分母为本月派单中已完成或已到完成时限的工单。</li>
            <li>售后人均派单为在职售后工程师的本月派单总数除以人数，包含零单人员。达部门人均以当月实际完成量除以人均派单。</li>
            <li>实际完成包含跨月完成。项目分类取企微所属项目，售后内容取表单售后内容或工单主题，未匹配项归入其他。</li>
          </ul>
        </el-popover>
      </header>

      <div class="detail-controls">
        <el-radio-group v-model="basis" aria-label="明细归月方式" @change="changeBasis">
          <el-radio-button value="submitted">按提交月</el-radio-button>
          <el-radio-button value="completed">按完成月</el-radio-button>
        </el-radio-group>
        <el-input v-model.trim="keyword" clearable class="order-search" aria-label="搜索工单"
                  placeholder="审批编号、主题或项目" maxlength="100" @keyup.enter="search" @clear="search">
          <template #append><el-button :icon="Search" aria-label="执行搜索" @click="search" /></template>
        </el-input>
        <el-select v-if="canViewTeam && report?.owners.length" v-model="owner" clearable filterable class="order-filter"
                   :empty-values="[null, undefined]" :value-on-clear="null"
                   aria-label="工单负责人" placeholder="全部负责人" @change="reloadDetails">
          <el-option v-for="person in report.owners" :key="person.id" :label="person.name" :value="person.id" />
        </el-select>
        <el-select v-model="projectCategory" clearable filterable class="order-filter" :value-on-clear="''"
                   aria-label="项目类别" placeholder="全部项目类别" @change="reloadDetails">
          <el-option v-for="project in report?.service_matrix?.projects || []" :key="project" :label="project" :value="project" />
        </el-select>
        <el-select v-model="serviceContent" clearable filterable class="order-filter service-filter" :value-on-clear="''"
                   aria-label="售后内容" placeholder="全部售后内容" @change="reloadDetails">
          <el-option v-for="content in report?.service_matrix?.contents || []" :key="content" :label="content" :value="content" />
        </el-select>
        <el-date-picker v-model="detailDay" type="date" format="MM 月 DD 日" value-format="YYYY-MM-DD"
                        aria-label="明细日期" placeholder="全部日期" class="date-filter"
                        :default-value="detailCalendarDate" :disabled-date="outsideMonth" @change="reloadDetails" />
      </div>
      <div v-if="basis === 'submitted' || activeFilter" class="detail-secondary">
        <div v-if="basis === 'submitted'" class="status-filters" role="group" aria-label="工单状态">
          <button v-for="entry in statusOptions" :key="entry.key" type="button" class="status-filter"
                  :class="{ active: !detailSubset && stage === entry.key }" :aria-pressed="!detailSubset && stage === entry.key"
                  @click="setStage(entry.key)">
            <i v-if="entry.key" class="status-dot" :class="entry.key" aria-hidden="true" />
            {{ entry.label }}<small v-if="!activeFilter && entry.count != null">{{ entry.count }}</small>
          </button>
        </div>
        <div v-if="activeFilter" class="applied-filters">
          <el-tag v-if="detailSubset" closable @close="clearSubset">{{ subsetLabels[detailSubset] }}</el-tag>
          <el-button link type="primary" @click="clearFilters">清除筛选</el-button>
        </div>
      </div>

      <div class="order-results" v-loading="loading">
        <ul v-if="detailReport?.items.length" class="ticket-list">
          <li v-for="row in detailReport.items" :key="row.sp_no">
            <button type="button" v-record-delete="orderRemoval(row)" class="ticket-row"
                    :aria-label="'查看工单 ' + row.sp_no + ' ' + row.subject" @click="selected = row">
              <span class="ticket-main">
                <strong>{{ row.subject }}</strong>
                <small>
                  <span class="jc-num">{{ row.sp_no }}</span><span>{{ row.project || row.project_category }}</span>
                  <span v-if="afterSalesMode">提单人 {{ row.submitter_name || '待核对' }}</span>
                </small>
              </span>
              <span class="ticket-owner"><el-icon aria-hidden="true"><User /></el-icon>{{ row.owner_name }}</span>
              <span class="ticket-times">
                <span v-for="column in timeColumns" :key="column.key" class="ticket-time">
                  <small>{{ column.label }}</small>
                  <time v-if="row[column.key]" :datetime="row[column.key]" class="jc-num">{{ orderTime(row[column.key]) }}</time>
                  <span v-else class="jc-muted">—</span>
                </span>
              </span>
              <span class="ticket-status" :class="row.stage"><i aria-hidden="true" />{{ orderStatuses[row.stage].label }}</span>
              <el-icon class="ticket-arrow" aria-hidden="true"><ArrowRight /></el-icon>
            </button>
          </li>
        </ul>
        <div v-else class="ticket-empty">
          <el-icon aria-hidden="true"><Document /></el-icon>
          <p>{{ loading ? '正在读取工单' : '该条件下暂无工单' }}</p>
        </div>
        <div v-if="detailReport?.total > pageSize" class="orders-pagination">
          <el-pagination :current-page="page" :page-size="pageSize" :total="detailReport.total" :pager-count="5"
                         layout="prev, pager, next" @update:current-page="changePage" />
        </div>
      </div>
    </section>

    <TechnicalOrderDrawer :order="selected" :show-submitter="afterSalesMode" :removal="selected && orderRemoval(selected)" @close="selected = null" />
    <el-dialog v-model="matrixOpen" title="人员工单交叉统计" width="min(1450px, calc(100vw - 24px))"
               align-center append-to-body destroy-on-close @closed="matrixClosed">
      <TechnicalOrderMatrix v-if="report?.service_matrix" :matrix="report.service_matrix" @select="inspectMatrix" />
    </el-dialog>
    </template>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowRight, Document, InfoFilled, Refresh, Search, User } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import api from '@/api/client'
import TechnicalEngineerOrders from '@/components/TechnicalEngineerOrders.vue'
import TechnicalOrderDrawer from '@/components/TechnicalOrderDrawer.vue'
import TechnicalOrderMatrix from '@/components/TechnicalOrderMatrix.vue'
import TechnicalOrderOverview from '@/components/TechnicalOrderOverview.vue'
import TechnicalOrderTeam from '@/components/TechnicalOrderTeam.vue'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { recordRemoval } from '@/composables/useRecordDeletion'
import { useAuth } from '@/store/auth'
import { currentOrderMonth, orderStatuses, orderTime } from '@/utils/technicalOrders'

const timeColumns = [
  { key: 'submitted_at', label: '提交' },
  { key: 'accepted_at', label: '接单' },
  { key: 'completed_at', label: '完成' },
]
const subsetLabels = { pending: '仅待处理', accepted: '仅已接单', carryover: '仅跨月完成' }

const auth = useAuth(), route = useRoute(), router = useRouter()
const canViewAll = computed(() => auth.profile?.is_admin || auth.can('technical_orders:team'))
const canViewTeam = computed(() => canViewAll.value || auth.can('technical_orders:department'))
const canDeleteOrder = computed(() => auth.profile?.is_admin || auth.hasDeleteGrant)
const defaultScope = () => canViewTeam.value && !canViewAll.value ? 'department' : 'after_sales'
const scope = ref(canViewTeam.value && route.query.view === 'engineers' ? 'engineers' : defaultScope())
const engineerMode = computed(() => scope.value === 'engineers')
const afterSalesMode = computed(() => canViewTeam.value && scope.value === 'after_sales')
const submitter = ref(null)
const submitters = ref([])
const submitterId = computed(() => afterSalesMode.value ? submitter.value?.id : undefined)
const submitterOptions = computed(() => {
  const people = [...submitters.value]
  if (submitter.value && !people.some(person => person.id === submitter.value.id)) people.push(submitter.value)
  const counts = new Map()
  for (const person of people) counts.set(person.name, (counts.get(person.name) || 0) + 1)
  return people.map(person => ({ ...person, label: counts.get(person.name) > 1 ? `${person.name} · ${person.id}` : person.name }))
})
const savedMonth = route.query.month
const month = ref(engineerMode.value && typeof savedMonth === 'string' && /^20\d{2}-(0[1-9]|1[0-2])$/.test(savedMonth)
  ? savedMonth : currentOrderMonth())
const engineerReport = ref(null)
const basis = ref('submitted')
const owner = ref(null)
const serviceContent = ref('')
const projectCategory = ref('')
const detailSubset = ref('')
const detailDay = ref('')
const stage = ref('')
const keyword = ref('')
const appliedKeyword = ref('')
const page = ref(1)
const pageSize = 15
const report = ref(null)
const loading = ref(false)
const error = ref('')
const selected = ref(null)
const details = ref(null)
const matrixOpen = ref(false)
const detailReport = computed(() => report.value?.basis === basis.value ? report.value : null)
const detailCalendarDate = computed(() => new Date(month.value + '-01T00:00:00'))
const activeFilter = computed(() => owner.value !== null || [serviceContent, projectCategory, detailSubset, detailDay, appliedKeyword].some(value => value.value))
const statusOptions = computed(() => [
  { key: '', label: '全部', count: report.value?.totals.order_count },
  ...Object.entries(orderStatuses).map(([key, status]) => ({
    key, label: status.label, count: report.value ? report.value.status_counts?.[key] ?? 0 : undefined,
  })),
])
let requestNumber = 0
let scrollAfterMatrix = false

const orderRemoval = row => canDeleteOrder.value ? recordRemoval('technical-order', row.sp_no,
  row.subject + ' · ' + row.sp_no, async () => {
    if (selected.value?.sp_no === row.sp_no) selected.value = null
    await load()
  }, { title: '删除项目工单', description: '确认从工作台移除此工单？移除后统计会更新，企业微信原审批和工作台操作记录可供核对。' }) : null

async function load(background = false) {
  const request = ++requestNumber
  const showEngineers = engineerMode.value
  if (!background) {
    loading.value = true
    error.value = ''
  }
  try {
    if (showEngineers) {
      const data = await api.get('/technical-orders/engineers', { month: month.value }, { silent: true })
      if (request === requestNumber) {
        engineerReport.value = data
        error.value = ''
      }
      return
    }
    const data = await api.get('/technical-orders', {
      month: month.value, scope: scope.value, basis: basis.value, owner: owner.value ?? undefined,
      submitter: submitterId.value,
      stage: stage.value || undefined, service_content: serviceContent.value || undefined,
      project_category: projectCategory.value || undefined, detail_subset: detailSubset.value || undefined,
      day: detailDay.value || undefined, keyword: appliedKeyword.value || undefined, page: page.value, page_size: pageSize,
    }, { silent: true })
    if (request !== requestNumber) return
    report.value = data
    if (afterSalesMode.value) submitters.value = data.submitters || []
    error.value = ''
    const last = Math.max(1, Math.ceil(data.total / pageSize))
    if (page.value > last) {
      page.value = last
      return load(background)
    }
    if (selected.value) await refreshSelected(data.items, request)
  } catch (err) {
    if (request === requestNumber) {
      if (showEngineers && err.code === 40301) engineerReport.value = null
      if (!background || !(showEngineers ? engineerReport.value : report.value)) error.value = err.message
    }
  } finally {
    if (request === requestNumber) loading.value = false
  }
}

async function refreshSelected(items, request) {
  const number = selected.value.sp_no
  let latest = items.find(row => row.sp_no === number)
  if (!latest) {
    const result = await api.get('/technical-orders', {
      month: month.value, scope: scope.value, submitter: submitterId.value, basis: 'either', sp_no: number, page_size: 1,
    }, { silent: true })
    latest = result.items[0]
  }
  if (request === requestNumber && selected.value?.sp_no === number) selected.value = latest || null
}

function changePage(value) {
  if (page.value === value) return
  page.value = value
  load()
}

function reloadDetails() {
  page.value = 1
  load()
}

function search() {
  appliedKeyword.value = keyword.value
  reloadDetails()
}

function updateDetailFilters(filter = {}) {
  owner.value = filter.ownerId ?? null
  serviceContent.value = filter.content || ''
  projectCategory.value = filter.project || ''
  detailSubset.value = filter.subset || ''
  detailDay.value = filter.day || ''
  stage.value = ''
  keyword.value = appliedKeyword.value = ''
}

function clearFilters() {
  updateDetailFilters()
  reloadDetails()
}

function changeSubmitter() {
  updateDetailFilters()
  selected.value = report.value = null
  reloadDetails()
}

function reloadScope() {
  if (engineerMode.value || route.query.view === 'engineers') {
    router.replace({ query: {
      ...route.query, view: engineerMode.value ? 'engineers' : undefined, month: engineerMode.value ? month.value : undefined,
      engineer: engineerMode.value ? route.query.engineer : undefined, source: engineerMode.value ? route.query.source : undefined,
    } })
  }
  if (!afterSalesMode.value) {
    submitter.value = null
    submitters.value = []
  }
  updateDetailFilters()
  engineerReport.value = null
  selected.value = report.value = null
  reloadDetails()
}

function changeBasis() {
  detailSubset.value = stage.value = ''
  reloadDetails()
}

function setStage(key) {
  stage.value = key
  detailSubset.value = ''
  reloadDetails()
}

function outsideMonth(value) {
  const selectedMonth = detailCalendarDate.value
  return value.getFullYear() !== selectedMonth.getFullYear() || value.getMonth() !== selectedMonth.getMonth()
}

function clearSubset() {
  detailSubset.value = ''
  reloadDetails()
}

function showDetails() {
  details.value?.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

function inspect(filter) {
  basis.value = filter.basis
  updateDetailFilters(filter)
  reloadDetails()
  showDetails()
}

function inspectMatrix(filter) {
  basis.value = filter.basis
  updateDetailFilters(filter)
  reloadDetails()
  scrollAfterMatrix = true
  matrixOpen.value = false
}

function matrixClosed() {
  if (scrollAfterMatrix) showDetails()
  scrollAfterMatrix = false
}

onMounted(load)
watch(canViewTeam, allowed => {
  if (!allowed && engineerMode.value) {
    scope.value = 'after_sales'
    reloadScope()
  }
})
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => !engineerMode.value && !loading.value && !document.hidden })
useBusinessRefresh(() => load(true), { interval: 60_000, enabled: () => engineerMode.value })
onBeforeUnmount(() => { requestNumber++ })
</script>

<style scoped>
.technical-orders { display: grid; gap: 16px; }
.orders-header { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 14px 20px; padding: 1px 0 5px; }
.orders-header h1 { margin: 0; color: var(--jc-ink); font-size: clamp(25px, 2.5vw, 33px); line-height: 1.25; font-weight: 700; letter-spacing: -.02em; }
.orders-source { display: flex; align-items: center; flex-wrap: wrap; gap: 5px 14px; margin-top: 9px; color: var(--jc-ink-3); font-size: 12px; line-height: 1.5; }
.source-provider { display: inline-flex; align-items: center; gap: 6px; color: var(--jc-ink-2); }
.source-provider i { width: 6px; height: 6px; border-radius: 50%; background: #588573; }
.orders-toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.scope-control { width: 154px; }
.submitter-control { width: 150px; }
.month-control { --el-date-editor-month-width: 151px; }
.orders-detail { min-width: 0; scroll-margin-top: calc(var(--jc-header-h) + 12px); }
.detail-header, .detail-heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 12px; }
.detail-header { justify-content: space-between; padding: 16px 18px 12px; }
.detail-heading h2 { margin: 0; font-size: 17px; font-weight: 650; }
.result-count { font-size: 12px; color: var(--jc-ink-3); }
.result-count b { color: var(--jc-brand); }
.rules { margin: 0; padding-left: 18px; line-height: 1.65; }
.rules li + li { margin-top: 5px; }
.detail-controls, .detail-secondary, .status-filters, .applied-filters { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.detail-controls { padding: 0 18px 10px; }
.order-search { flex: 1 1 205px; max-width: 320px; }
.order-search :deep(.el-input-group__append) { padding-inline: 13px; color: var(--jc-ink-2); }
.order-filter { width: 144px; }
.service-filter { width: 174px; }
.date-filter { --el-date-editor-width: 130px; }
.detail-secondary { justify-content: space-between; padding: 0 18px 10px; }
.status-filters { gap: 5px; }
.status-filter { display: inline-flex; gap: 4px; align-items: center; line-height: 1.2; border: 1px solid transparent; border-radius: 6px; background: transparent; font: inherit; font-size: 12px; color: var(--jc-ink-2); cursor: pointer; padding: 5px 8px; }
.status-filter:hover { background: var(--jc-brand-50); }
.status-filter.active { border-color: #dae3f3; background: #eff3fa; color: var(--jc-brand); font-weight: 600; }
.status-filter small { color: var(--jc-ink-3); font-size: 11px; }
.status-dot, .ticket-status i { width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex: 0 0 6px; }
.status-dot.waiting, .ticket-status.waiting { color: #875713; }
.status-dot.in_progress, .ticket-status.in_progress { color: #2b5192; }
.status-dot.completed, .ticket-status.completed { color: #26634e; }
.status-dot.unverified, .ticket-status.unverified { color: #5a6373; }
.ticket-status.waiting { background: #fbf1dc; }
.ticket-status.in_progress { background: #edf2fb; }
.ticket-status.completed { background: #e9f3ed; }
.ticket-status.unverified { background: #edf0f4; }
.order-results { min-height: 92px; border-top: 1px solid var(--jc-line-2); }
.ticket-list { list-style: none; padding: 0; margin: 0; }
.ticket-list li + li { border-top: 1px solid var(--jc-line-2); }
.ticket-row { width: 100%; display: grid; grid-template-columns: minmax(150px, 1.45fr) minmax(80px, .55fr) minmax(255px, 1.63fr) 76px 13px; align-items: center; gap: 10px 15px; text-align: left; padding: 13px 18px; color: var(--jc-ink); border: 0; background: transparent; font: inherit; cursor: pointer; }
.ticket-row:hover, .ticket-row:focus-visible { background: #f6f8fc; }
.ticket-main { min-width: 0; display: grid; gap: 5px; }
.ticket-main strong { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.ticket-main small { display: flex; flex-wrap: wrap; gap: 3px 9px; color: var(--jc-ink-3); font-size: 11.5px; }
.ticket-main small span { overflow-wrap: anywhere; }
.ticket-owner { display: flex; align-items: center; gap: 5px; color: var(--jc-ink-2); min-width: 0; font-size: 12px; overflow-wrap: anywhere; }
.ticket-owner .el-icon { color: #7486a5; }
.ticket-times { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; }
.ticket-time { display: grid; gap: 3px; color: var(--jc-ink-2); font-size: 12px; }
.ticket-time small { color: var(--jc-ink-3); font-size: 11px; }
.ticket-time time { white-space: normal; }
.ticket-status { justify-self: start; display: inline-flex; align-items: center; gap: 5px; border-radius: 12px; padding: 4px 8px; font-size: 11px; white-space: nowrap; }
.ticket-arrow { color: var(--jc-ink-3); }
.ticket-empty { min-height: 126px; display: grid; align-content: center; justify-items: center; gap: 7px; color: var(--jc-ink-3); font-size: 13px; }
.ticket-empty .el-icon { font-size: 20px; }
.ticket-empty p { margin: 0; }
.orders-pagination { display: flex; justify-content: flex-end; padding: 0 18px 13px; }
@media (max-width: 1080px) {
  .ticket-row { grid-template-columns: minmax(0, 1fr) minmax(72px, .34fr) 74px 12px; grid-template-areas: 'main owner status arrow' 'times times times .'; }
  .ticket-main { grid-area: main; }
  .ticket-owner { grid-area: owner; }
  .ticket-times { grid-area: times; background: #f8f9fc; border-radius: 6px; padding: 7px 9px; }
  .ticket-status { grid-area: status; }
  .ticket-arrow { grid-area: arrow; }
}
@media (max-width: 560px) {
  .orders-header { align-items: stretch; }
  .orders-toolbar { gap: 6px; }
  .scope-control, .month-control, .submitter-control { flex: 1 1 120px; min-width: 0; }
  .engineer-workspace .orders-toolbar { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr) auto; }
  .engineer-workspace :is(.scope-control, .month-control) { --el-date-editor-width: 100%; width: 100%; }
  .refresh-orders { padding-inline: 9px; }
  .refresh-orders :deep(.el-icon + span), .refresh-label { display: none; }
  .detail-header, .detail-controls, .detail-secondary, .ticket-row { padding-inline: 12px; }
  .detail-controls .el-radio-group { width: 100%; }
  .order-search { flex: 1 0 100%; max-width: none; }
  .order-filter, .date-filter { flex: 1 1 112px; min-width: 0; width: auto; }
  .ticket-row { grid-template-columns: minmax(0, 1fr) auto 12px; grid-template-areas: 'main status arrow' 'owner owner owner' 'times times times'; gap: 7px; }
  .ticket-main strong { font-size: 13px; }
}
</style>
