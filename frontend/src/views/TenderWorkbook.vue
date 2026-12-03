<template>
  <div v-if="selected" class="jc-page tender-page">
    <PageHeader eyebrow="招标与在建" :title="selected.name">
      <template v-if="selected.progress || selected.archiveCategory" #meta>
        <div class="jc-row wrap">
          <span v-if="selected.progress" class="jc-small jc-muted">{{ selected.progress }}</span>
          <StatusPill v-if="selected.archiveCategory" :text="`已归档 · ${ARCHIVE_CATEGORIES[selected.archiveCategory]}`" tone="up" />
        </div>
      </template>
      <el-button @click="closeProject">返回项目列表</el-button>
      <el-button v-if="!selected.archiveCategory" aria-haspopup="dialog" @click="showFeedback(selected, true)">归档</el-button>
      <el-button plain type="primary" aria-haspopup="dialog" @click="showFeedback(selected)">互动反馈</el-button>
    </PageHeader>
    <div class="jc-stack project-detail" v-loading="detailLoading">
      <Panel :title="isTender ? '招标安排' : '项目安排'">
        <dl class="project-detail-fields">
          <dt>{{ isTender ? '运营商' : '对接单位' }}</dt><dd>{{ selected.customers || '待定' }}</dd>
          <template v-if="isTender"><dt>开标时间</dt><dd>{{ selected.dates || '待定' }}</dd></template>
          <template v-else-if="selected.parties"><dt>签约主体</dt><dd>{{ selected.parties }}</dd></template>
          <template v-if="selected.lots.length > 1"><dt>标段</dt><dd>{{ selected.lots.length }} 个</dd></template>
        </dl>
      </Panel>
      <el-alert v-if="detailError" :title="detailError" type="error" :closable="false" show-icon />
      <Panel v-for="(record, index) in detail?.rows || []" :key="record.row"
        :title="detail.rows.length > 1 ? `标段明细 ${index + 1}` : '原表记录'">
        <dl class="project-detail-fields">
          <template v-for="cell in visibleFields(record.cells)" :key="cell.address">
            <dt>{{ fieldLabel(cell.label) }}</dt>
            <dd>{{ cell.text || '' }}
              <a v-for="(href, i) in cell.links" :key="href" :href="href" target="_blank" rel="noopener noreferrer">查看附件{{ cell.links.length > 1 ? ' ' + (i + 1) : '' }}</a>
            </dd>
          </template>
        </dl>
      </Panel>
    </div>
  </div>
  <div v-else class="jc-page tender-page">
    <PageHeader eyebrow="项目管理" title="招标与在建"
      :desc="viewingCompetitors ? '按学校跟进对手合同与最新动态。' : '按项目查看招标进度和已建设或已中标待签的项目。'">
      <WecomAuthorizationAction v-if="canSync" :source="data?.source" compact />
      <el-button v-if="canSync && data.source.url" tag="a" :href="data.source.url" target="_blank" rel="noopener noreferrer">打开企微原表</el-button>
      <el-button v-if="canSync" :loading="syncing" @click="syncNow">检查表格更新</el-button>
      <el-button :loading="viewingCompetitors ? competitorPanel?.loading : loading" @click="refreshPage">刷新页面</el-button>
    </PageHeader>

    <el-alert v-if="error && !viewingCompetitors" :title="error" type="error" :closable="false" show-icon class="mb-16" />
    <div v-if="data?.active && canSync" class="jc-card sync-status mb-16">
        <div class="jc-row wrap"><b>{{ data.source.title }}</b><span>版本 {{ data.source.revision }}</span>
          <StatusPill :text="data.source.stale ? '需检查同步' : '自动同步中'" :tone="data.source.stale ? 'warn' : 'up'" />
        </div>
        <p class="jc-muted jc-small">最近检查 {{ datetime(data.source.checked_at) }} · 最近更新 {{ datetime(data.source.synced_at) }}</p>
        <el-alert v-if="data.source.stale" :title="data.source.last_error || '当前显示最近一次完整数据。'" type="warning" :closable="false">
          <WecomAuthorizationAction v-if="data.source.authorization_required" :source="data.source" urgent show-retry :loading="syncing" @retry="syncNow" />
        </el-alert>
    </div>

    <div v-if="data?.active || canViewCompetitors" class="jc-grid project-modules"
         :class="canViewProjects ? (canViewCompetitors ? 'c4' : 'c3') : undefined"
         role="group" aria-label="项目分类">
        <button v-for="mod in modules" :key="mod.key" type="button" class="jc-card project-module"
          :aria-pressed="!viewingCompetitors && activeModule?.key === mod.key" :disabled="!mod.sheet"
          aria-controls="tender-project-list" @click="chooseModule(mod)">
          <span class="module-label">{{ mod.label }}</span>
          <span class="jc-num module-value">{{ mod.sheet?.summary.groups ?? '—' }}<small> 个</small></span>
          <span class="module-meta jc-small jc-muted">{{ mod.sheet ? moduleCaption(mod) : '暂无来源子表' }}</span>
          <span v-if="mod.sheet?.summary.amount.value != null" class="module-meta jc-small jc-muted">
            {{ compact(mod.sheet.summary.amount.label) }}：<b class="jc-num">{{ moneyText(mod.sheet.summary.amount.value) }} 元</b>
          </span>
        </button>
        <button v-if="canViewCompetitors" type="button" class="jc-card project-module competitor-module"
          :aria-pressed="viewingCompetitors" aria-controls="tender-competitor-list" @click="showCompetitors">
          <span class="module-label">竞争对手</span>
          <span class="jc-num module-value">{{ competitorSummary?.records ?? '—' }}<small> 条</small></span>
          <span v-if="competitorSummary" class="module-meta jc-small jc-muted">
            {{ competitorSummary.schools }} 所学校 · {{ competitorSummary.competitors }} 家对手
          </span>
          <span v-if="competitorSummary" class="module-meta jc-small jc-muted">
            30 天内到期 <b>{{ competitorSummary.expiring }} 条</b>
          </span>
        </button>
        <button v-if="data?.active && canViewProjects" type="button" class="jc-card project-module archive-module"
          aria-haspopup="dialog" @click="archiveOpen = true">
          <span class="module-label">归档总汇</span>
        </button>
    </div>

    <CompetitorProjects v-if="viewingCompetitors" id="tender-competitor-list" ref="competitorPanel"
                        class="mt-16" @changed="loadCompetitorSummary" />
    <section v-else-if="data?.active" id="tender-project-list" class="mt-16" aria-label="项目列表">
        <el-alert v-if="data.sheet?.warning" :title="data.sheet.warning" type="warning" :closable="false" show-icon class="mb-16" />
        <Panel v-if="activeModule" class="project-list" :title="activeModule.label" :sub="`共 ${filtered.length} 个项目`" :padding="false" :loading="loading">
          <template #extra>
            <div class="project-filters">
              <el-input v-model="keyword" aria-label="搜索项目" placeholder="项目名称 / 单位 / 负责人" clearable class="project-search" />
              <el-select v-if="progressOptions.length" v-model="progress" :aria-label="isTender ? '进度' : '项目类型'"
                :placeholder="isTender ? '进度' : '项目类型'" clearable class="project-progress-filter">
                <el-option v-for="opt in progressOptions" :key="opt" :label="opt" :value="opt" />
              </el-select>
              <el-select v-if="isTender && years.length" v-model="year" aria-label="开标年份" placeholder="开标年份" clearable class="project-year">
                <el-option v-for="opt in years" :key="opt" :label="opt + ' 年'" :value="opt" />
                <el-option v-if="hasUndated" label="日期未注明" value="undated" />
              </el-select>
              <WorkbookArchiveFilter v-model="archiveCategory" class="project-archive-filter" />
            </div>
          </template>

          <p class="project-scroll-hint jc-small jc-muted">列表可左右滑动，点击项目名称查看详情。</p>
          <el-table v-if="shown.length" :data="shown" row-key="group" class="project-table" @row-click="openProject" @row-contextmenu="sourceMenu">
            <el-table-column label="序号" width="56" align="center">
              <template #default="{ row }"><span class="jc-num jc-muted">{{ row.sequence ?? '—' }}</span></template>
            </el-table-column>
            <el-table-column label="项目名称" min-width="215">
              <template #default="{ row }">
                <button type="button" class="project-name" :aria-label="`查看项目：${row.name}`" @click.stop="openProject(row)">{{ row.name }}</button>
                <div v-if="row.lots.length > 1 || row.archiveCategory" class="jc-row wrap">
                  <span v-if="row.lots.length > 1" class="jc-small jc-muted">{{ row.lots.length }} 条标段明细</span>
                  <StatusPill v-if="row.archiveCategory" :text="ARCHIVE_CATEGORIES[row.archiveCategory]" tone="info" />
                </div>
              </template>
            </el-table-column>
            <el-table-column :label="isTender ? '运营商' : '对接单位'" min-width="88">
              <template #default="{ row }">{{ row.customers || '—' }}</template>
            </el-table-column>
            <el-table-column v-if="!isTender" label="项目类型" min-width="96">
              <template #default="{ row }"><span class="project-progress">{{ row.progress || '—' }}</span></template>
            </el-table-column>
            <LatestFollowupColumns content-label="最新跟进进度" :source-progress="isTender" />
            <el-table-column v-if="isTender" label="开标时间" min-width="112">
              <template #default="{ row }"><span class="jc-num">{{ row.dates || '待定' }}</span></template>
            </el-table-column>
            <el-table-column v-else label="我方签约主体" min-width="115">
              <template #default="{ row }">{{ row.parties || '—' }}</template>
            </el-table-column>
            <el-table-column :label="isTender ? '责任人' : '实际跟进人'" min-width="94">
              <template #default="{ row }">{{ row.owners || '—' }}</template>
            </el-table-column>
            <el-table-column v-if="hasAmounts" :label="isTender ? '预计金额（元）' : '合同金额（元）'" min-width="118" align="right">
              <template #default="{ row }"><span v-if="row.lots.length === 1 && row.amount != null" class="jc-num">{{ moneyText(row.amount) }}</span><span v-else class="jc-muted">{{ row.lots.length > 1 ? '见标段' : '—' }}</span></template>
            </el-table-column>
            <el-table-column label="操作" width="134" fixed="right">
              <template #default="{ row }">
                <el-button link type="primary" aria-haspopup="dialog" @click.stop="showFeedback(row)">跟踪反馈</el-button>
                <el-button v-if="!row.archiveCategory" link type="primary" aria-haspopup="dialog" @click.stop="showFeedback(row, true)">归档</el-button>
              </template>
            </el-table-column>
          </el-table>
          <el-empty v-else description="暂无符合条件的项目" :image-size="80" />
          <div v-if="filtered.length > perPage" class="project-pager">
            <el-pagination :current-page="page" :page-size="perPage" :total="filtered.length"
              :pager-count="5" layout="prev, pager, next" @current-change="page = $event" />
          </div>
        </Panel>
        <el-empty v-else description="暂无可用的项目数据" />
    </section>
    <el-skeleton v-else-if="loading" :rows="7" animated />
    <el-empty v-else-if="data" description="暂无已同步的项目数据" />

  </div>
  <WorkbookArchiveSummary v-model="archiveOpen" view="tender" />
  <WorkbookFeedbackDialog ref="feedbackDialog" :dialog-title="selected ? '互动反馈' : '跟踪反馈'" />
</template>

<script setup>
import { recordRemoval, rowDeletion } from '@/composables/useRecordDeletion'
import LatestFollowupColumns from '@/components/records/LatestFollowupColumns.vue'
import WorkbookArchiveFilter from '@/components/WorkbookArchiveFilter.vue'
import WorkbookArchiveSummary from '@/components/WorkbookArchiveSummary.vue'
import WorkbookFeedbackDialog from '@/components/WorkbookFeedbackDialog.vue'
import CompetitorProjects from './tender/CompetitorProjects.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { useAuth } from '@/store/auth'
import { datetime } from '@/utils/format'
import { ARCHIVE_CATEGORIES } from '@/utils/workbookArchive'

const endpoint = '/business-workbook/tender'
const categories = [{ key: 'tender', label: '招标项目' }, { key: 'pending', label: '在建项目' }]
const rowSize = 100, perPage = 24
const route = useRoute(), router = useRouter(), auth = useAuth()
const sourceMenu = rowDeletion(row => auth.canDelete('project:key', 'milestone:write') &&
  recordRemoval('workbook-tender', row.group, row.name, () => load(), {
    query: { sheet: data.value?.sheet.id, revision: data.value?.source.revision }, title: '删除工作台项目',
    description: `确认从工作台移除「${row.name}」？企微原表及历史记录保留供核对。`,
  }))
const data = ref(null), loading = ref(false), syncing = ref(false), error = ref('')
const feedbackDialog = ref(null)
const archiveOpen = ref(false)
const keyword = ref(''), progress = ref(''), year = ref(''), archiveCategory = ref(''), page = ref(1)
const detailLoading = ref(false), detailError = ref(''), detail = ref(null)
const competitorPanel = ref(null), competitorSummary = ref(null)
const canViewProjects = computed(() => auth.hasMenu('tender_projects'))
const canViewCompetitors = computed(() => auth.hasMenu('competitor_projects'))
const viewingCompetitors = computed(() => canViewCompetitors.value && (!canViewProjects.value || route.query.view === 'competitors'))
const canSync = computed(() => !viewingCompetitors.value && auth.profile?.is_admin === true && data.value?.source?.can_sync === true)
const modules = computed(() => canViewProjects.value
  ? categories.map(mod => ({ ...mod, sheet: data.value?.sheets?.find(s => s.profile === mod.key) }))
  : [])
const activeModule = computed(() => modules.value.find(mod => mod.sheet?.id && mod.sheet.id === data.value?.sheet?.id))
const isTender = computed(() => activeModule.value?.key === 'tender')
let request = 0, detailRequest = 0, summaryRequest = 0

function moduleCaption(mod) {
  return mod.key === 'tender' ? `${mod.sheet.summary.count} 条标段明细` : '已建设或已中标待签'
}
const compact = value => (value || '').replace(/\s+/g, '')
const matchText = value => compact(String(value ?? '').normalize('NFKC')).toLocaleLowerCase()
function moneyText(value) {
  const [integer, decimals = ''] = String(value).split('.')
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + '.' + decimals.padEnd(2, '0')
}
function joined(lots, key) { return [...new Set(lots.map(row => row[key]).filter(Boolean))].join('、') }
const projects = computed(() => {
  const groups = new Map()
  for (const row of data.value?.items || []) {
    if (!groups.has(row.group_row)) groups.set(row.group_row, [])
    groups.get(row.group_row).push(row)
  }
  return [...groups].map(([group, lots]) => {
    const lead = lots.find(row => row.row === group) || lots[0]
    return { group, lots, name: lead.name, sequence: lead.sequence, progress: joined(lots, 'progress'),
      amount: lead.amount, customers: joined(lots, 'customer'), owners: joined(lots, 'owner'),
      parties: joined(lots, 'party'), dates: joined(lots, 'date'), archiveCategory: lead.archive_category,
      latest_feedback: lead.latest_feedback }
  })
})
const selected = computed(() => {
  if (viewingCompetitors.value) return null
  const { row, sheet, revision } = route.query
  if (typeof row !== 'string' || !/^[1-9]\d*$/.test(row)) return null
  if (sheet && sheet !== 'all' && sheet !== data.value?.sheet?.id) return null
  if (revision && revision !== data.value?.source?.revision) return null
  return projects.value.find(project => project.lots.some(lot => lot.row === Number(row)))
})
const hasAmounts = computed(() => projects.value.some(project => project.lots.length === 1 && project.amount != null))
const progressOptions = computed(() => [...new Set((data.value?.items || []).map(row => row.progress).filter(Boolean))])
const years = computed(() => data.value?.years || [])
const hasUndated = computed(() => data.value?.items.some(row => !row.date_value))
const filtered = computed(() => {
  const wanted = matchText(keyword.value)
  return projects.value.filter(project => (!archiveCategory.value || (project.archiveCategory || 'unarchived') === archiveCategory.value) && project.lots.some(row =>
    (!progress.value || row.progress === progress.value) &&
    (!year.value || (year.value === 'undated' ? !row.date_value : row.date_value?.startsWith(year.value + '-'))) &&
    (!wanted || matchText([row.name, row.sequence, row.customer, row.owner, row.progress, row.party, row.note].join(' ')).includes(wanted))))
})
const shown = computed(() => {
  const first = (page.value - 1) * perPage
  return filtered.value.slice(first, first + perPage)
})
watch([keyword, progress, year, archiveCategory], () => { page.value = 1 })
watch(() => filtered.value.length, count => { page.value = Math.min(page.value, Math.max(1, Math.ceil(count / perPage))) })

function chooseModule(mod) {
  if (!mod.sheet || (!viewingCompetitors.value && activeModule.value?.key === mod.key && !loading.value)) return
  return router.push({ name: 'tender-projects', query: { sheet: mod.sheet.id } })
}
function showCompetitors() {
  if (!viewingCompetitors.value) {
    return router.push({ name: 'tender-projects', query: { sheet: route.query.sheet, view: 'competitors' } })
  }
}
async function loadCompetitorSummary() {
  const id = ++summaryRequest
  if (!canViewCompetitors.value) {
    competitorSummary.value = null
    return
  }
  try {
    const summary = await api.get('/competitor-projects', { page_size: 1 }, { silent: true })
    if (id === summaryRequest) competitorSummary.value = summary.stats
  } catch {
    if (id === summaryRequest) competitorSummary.value = null
  }
}
function refreshPage() {
  if (viewingCompetitors.value) {
    loadCompetitorSummary()
    return competitorPanel.value?.load()
  }
  return load()
}
function visibleFields(cells) { return cells.filter(cell => cell.text != null || cell.links?.length) }
function fieldLabel(label) { return /^[A-Z]+$/.test(label) ? '其他说明' : label }
function openProject(project) {
  return router.push({ name: 'tender-projects', query: {
    ...route.query, row: project.group, revision: data.value.source.revision,
  } })
}
function showFeedback(project, archive = false) {
  feedbackDialog.value?.show({ kind: 'workbook-tender', id: project.group, sheet: data.value.sheet.id, revision: data.value.source.revision },
    project.name, isTender.value ? '记录招标准备、开标节点、中标进展或待协调事项。' : '记录工程、验收、签约或交付进展。', archive)
}
function closeProject() {
  const { row, revision, ...query } = route.query
  const list = { name: 'tender-projects', query }
  if (window.history.state?.back === router.resolve(list).fullPath) router.back()
  else router.replace(list)
}
async function loadDetail([group, sheet, revision]) {
  const id = ++detailRequest
  detail.value = null
  detailError.value = ''
  detailLoading.value = Boolean(group)
  if (!group) return
  try {
    const result = await api.get(endpoint + `/rows/${encodeURIComponent(sheet)}/${group}`, { revision }, { silent: true })
    if (id === detailRequest) detail.value = result
  } catch (e) {
    if (id === detailRequest) detailError.value = e.message || '暂时无法读取项目详情。'
  } finally { if (id === detailRequest) detailLoading.value = false }
}
async function load(quiet = false) {
  const id = ++request
  if (!canViewProjects.value) {
    data.value = null
    error.value = ''
    loading.value = false
    return
  }
  if (!quiet) loading.value = true
  const requested = typeof route.query.sheet === 'string' && route.query.sheet !== 'all' ? route.query.sheet : ''
  try {
    const params = { size: rowSize, ...(requested ? { sheet: requested } : {}) }
    const first = await api.get(endpoint, params, { silent: true })
    if (id !== request) return
    const items = [...(first.items || [])]
    for (let part = 2; items.length < first.total; part++) {
      const more = await api.get(endpoint, { ...params, page: part }, { silent: true })
      if (id !== request) return
      // A sync during pagination must not mix rows or split a project's lots.
      if (more.source?.revision !== first.source?.revision || more.sheet?.id !== first.sheet?.id ||
          more.page !== part || more.total !== first.total || !more.items.length) {
        throw new Error('表格正在更新，请刷新后查看。')
      }
      items.push(...more.items)
    }
    if (selected.value && data.value.source.revision !== first.source?.revision) {
      ElMessage.info('原表已更新，请重新打开最新项目。')
      closeProject()
    }
    data.value = { ...first, items }
    error.value = ''
  } catch (e) {
    if (id === request) {
      if (!quiet || e.code === 40301) data.value = null
      error.value = e.message || '暂时无法读取项目。'
    }
  } finally { if (id === request) loading.value = false }
}
async function syncNow() {
  syncing.value = true
  try {
    const result = await api.post('/business-workbook/sync?view=tender', {}, { timeout: 240000 })
    ElMessage.success(result.changed ? '表格已同步' : '已是企微最新版本')
  } catch { /* The API displays its error. */ }
  finally { syncing.value = false; await load() }
}
watch([() => route.query.sheet, canViewProjects], () => {
  if (route.name !== 'tender-projects') return
  keyword.value = progress.value = year.value = archiveCategory.value = ''
  page.value = 1
  load()
}, { immediate: true })
watch([() => selected.value?.group, () => data.value?.sheet?.id, () => data.value?.source?.revision], loadDetail)
watch(canViewCompetitors, loadCompetitorSummary, { immediate: true })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => !loading.value && !syncing.value && data.value?.active })
onBeforeUnmount(() => { request++; detailRequest++; summaryRequest++ })
</script>

<style scoped>
.mb-16 { margin-bottom: 16px; }
.tender-page, .project-list { min-width: 0; }
.sync-status { padding: 14px 18px; }
.sync-status p { margin: 6px 0 0; }
.project-module {
  text-align: left; display: flex; flex-direction: column; align-items: flex-start; gap: 8px;
  padding: 16px 18px; color: var(--jc-ink); min-width: 0; font: inherit; cursor: pointer;
}
.project-module[aria-pressed='true'], .project-module:hover:not(:disabled) { border-color: var(--jc-brand); }
.project-module[aria-pressed='true'] .module-label { color: var(--jc-brand); }
.project-module:disabled { opacity: .65; cursor: default; }
.archive-module { justify-content: center; min-height: 62px; }
.module-label { font-size: 15px; font-weight: 600; }
.module-value { font-size: 28px; font-weight: 600; line-height: 1.2; }
.module-value small { font-size: 13px; font-weight: normal; color: var(--jc-ink-3); }
.module-meta { overflow-wrap: anywhere; }
.module-meta b { color: var(--jc-ink-2); font-weight: 500; }
.project-filters { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.project-search { width: 220px; max-width: 100%; }
.project-progress-filter { width: 132px; }
.project-year { width: 112px; }
.project-archive-filter { width: 136px; }
.project-table { width: 100%; }
.project-table :deep(.el-table__row) { cursor: pointer; }
.project-table :deep(.cell) { overflow-wrap: anywhere; }
.project-name { border: 0; padding: 0; background: none; color: var(--jc-brand); font: inherit; font-weight: 500; line-height: 1.6; text-align: left; cursor: pointer; overflow-wrap: anywhere; }
.project-name:hover { text-decoration: underline; }
.project-name:focus-visible { outline: 2px solid var(--jc-brand); outline-offset: 2px; border-radius: 2px; }
.project-progress { white-space: normal; line-height: 1.6; }
.project-scroll-hint { display: none; }
.project-pager { display: flex; justify-content: flex-end; padding: 6px 16px 14px; }
.project-detail { min-height: 75px; }
.project-detail-fields { display: grid; grid-template-columns: minmax(90px, 1fr) minmax(0, 2.5fr); gap: 9px 12px; margin: 0; }
.project-detail-fields dt { color: var(--jc-ink-3); }
.project-detail-fields dd { margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.project-detail-fields a { display: block; }
@media (max-width: 760px) {
  .project-list :deep(.hd) { flex-wrap: wrap; }
  .project-list :deep(.extra) { width: 100%; }
  .project-filters { width: 100%; }
  .project-scroll-hint { display: block; margin: 10px 16px; }
}
@media (max-width: 560px) {
  .project-modules { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .project-module { padding: 12px; }
  .module-value { font-size: 24px; }
  .project-search { width: 100%; }
}
</style>
