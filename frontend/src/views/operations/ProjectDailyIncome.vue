<template>
  <section v-loading="loading" class="daily-income" aria-label="项目日收入">
    <header class="jc-row between wrap">
      <div>
        <h3>项目日收入</h3>
        <p v-if="source?.paused" class="jc-small jc-muted">收入来源暂停，暂按 0 统计</p>
        <p v-else-if="source?.synced_at" class="jc-small jc-muted"><template v-if="xiyouImport">银行收款</template>更新于 {{ datetime(source.synced_at) }}<template v-if="source.enabled"> · 每 {{ source.poll_minutes / 60 }} 小时检查</template></p>
        <p v-if="source?.retry_at" class="jc-small jc-muted" role="status">连接暂时中断，系统将自动重试，当前显示上次同步数据。</p>
        <p v-if="xiyouImport" class="jc-small jc-muted">{{ xiyouImport.uploaded_at ? '西柚订单上传于 ' + datetime(xiyouImport.uploaded_at) : '西柚订单待上传' }}</p>
      </div>
      <div class="jc-row wrap daily-controls">
        <XiyouOrderUpload v-if="xiyouImport?.can_upload" :project-id="projectId" @saved="reloadAfterUpload" />
        <el-button v-if="source && !source.paused" @click="sourcesOpen = true">数据来源<span v-if="source.review?.count"> · {{ source.review.count }} 项待核对</span></el-button>
        <el-select v-if="data?.months.length" :model-value="data.month" aria-label="查看收款月份" class="daily-month" @change="selectMonth">
          <el-option v-for="period in data.months" :key="period" :label="monthLabel(period)" :value="period" />
        </el-select>
      </div>
    </header>

    <el-alert v-if="warning" :title="warning" type="warning" :closable="false" show-icon />
    <template v-if="data?.count || source?.paused">
      <div class="daily-metrics">
        <div class="daily-metric primary"><span>本月实收</span><strong>{{ money(data.totals.total) }}</strong><small>{{ data.count }} 笔 · {{ data.days.length }} 天有收款</small></div>
        <div class="daily-metric"><span>银行收款</span><strong>{{ money(data.totals.bank) }}</strong></div>
        <div class="daily-metric">
          <span>{{ secondaryLabel }}</span><strong>{{ money(data.totals[secondary]) }}</strong>
          <el-button v-if="xiyouImport" class="daily-school-action" link type="primary" @click="schoolsOpen = true">按学校查看</el-button>
        </div>
      </div>
      <section v-if="data.count" class="daily-chart">
        <Chart :option="chart" height="208px" @click="pickChartDay" />
      </section>
      <el-table v-if="data.count" :data="data.days" stripe aria-label="按日汇总">
        <el-table-column label="收款日期" prop="date" min-width="122" />
        <el-table-column label="银行收款" min-width="125" align="right">
          <template #default="{ row }">{{ money(row.bank) }}</template>
        </el-table-column>
        <el-table-column :label="secondaryLabel" min-width="125" align="right">
          <template #default="{ row }">{{ money(row[secondary]) }}</template>
        </el-table-column>
        <el-table-column label="当日合计" min-width="125" align="right">
          <template #default="{ row }"><strong>{{ money(row.total) }}</strong></template>
        </el-table-column>
        <el-table-column label="笔数" prop="count" width="74" align="right" />
        <el-table-column label="操作" width="92" align="center">
          <template #default="{ row }"><el-button link type="primary" @click="showDay(row.date)">明细</el-button></template>
        </el-table-column>
      </el-table>
    </template>
    <el-empty v-else-if="data && !loading" :image-size="64" :description="emptyText" />

    <el-dialog v-model="dayOpen" :title="day + ' 收款明细'" width="min(760px, 96vw)" append-to-body @closed="clearDay">
      <el-table v-loading="detailLoading" :data="details?.items || []" stripe>
        <el-table-column label="来源" :width="xiyouImport ? 126 : 96">
          <template #default="{ row }">{{ sourceLabels[row.source] }}</template>
        </el-table-column>
        <el-table-column label="实收金额" align="right" min-width="110">
          <template #default="{ row }">{{ money(row.amount) }}</template>
        </el-table-column>
        <el-table-column :label="xiyouImport ? '学校 / 项目 / 摘要' : '项目 / 摘要'" min-width="172">
          <template #default="{ row }">
            <div v-if="receiptLabel(row)">{{ receiptLabel(row) }}</div>
            <div v-if="row.memo && row.memo !== receiptLabel(row)" class="jc-muted">{{ row.memo }}</div>
          </template>
        </el-table-column>
        <el-table-column label="原表位置" min-width="115">
          <template #default="{ row }">{{ row.sheet }} · 第 {{ row.row }} 行</template>
        </el-table-column>
      </el-table>
      <el-alert v-if="detailError" :title="detailError" type="warning" :closable="false" />
      <el-pagination v-if="details?.count > details?.size" :current-page="details.page" :page-size="details.size"
        :total="details.count" layout="prev, pager, next" @current-change="loadDetails" />
    </el-dialog>

    <el-dialog v-model="schoolsOpen" title="西柚订单收入按学校汇总" width="min(600px, 96vw)" append-to-body @close="schoolQuery = ''">
      <p v-if="data?.month" class="jc-muted school-month">{{ monthLabel(data.month) }}</p>
      <template v-if="data?.xiyou_schools?.length">
        <el-input v-model="schoolQuery" aria-label="搜索学校" placeholder="搜索学校" clearable />
        <el-table :data="visibleSchools" aria-label="按学校汇总" empty-text="没有匹配的学校" class="mt-8" stripe max-height="420">
          <el-table-column label="学校" min-width="136">
            <template #default="{ row }">{{ schoolLabel(row.school_name) }}</template>
          </el-table-column>
          <el-table-column label="订单数" prop="count" width="75" align="right" />
          <el-table-column label="订单收入" min-width="108" align="right">
            <template #default="{ row }"><strong>{{ money(row.amount) }}</strong></template>
          </el-table-column>
        </el-table>
      </template>
      <el-empty v-else :image-size="50" description="所选月份暂无西柚订单" />
    </el-dialog>

    <el-dialog v-model="sourcesOpen" title="日收入数据来源" width="min(620px, 96vw)" append-to-body @open="resetReview">
      <ul class="daily-sources">
        <li v-for="document in source?.documents" :key="document.kind">
          <a v-if="document.url" :href="document.url" target="_blank" rel="noopener noreferrer">{{ document.title }}</a>
          <span v-else>{{ document.title }}</span>
        </li>
      </ul>
      <p v-if="source?.checked_at" class="jc-muted">最近检查 {{ datetime(source.checked_at) }}</p>
      <p v-if="source?.error_detail" class="jc-muted">{{ source.error_detail }}</p>
      <p v-if="xiyouImport?.filename" class="jc-muted">最近上传 {{ xiyouImport.filename }}</p>
      <el-radio-group v-if="source?.review?.source_count" v-model="reviewScope" aria-label="核对范围" @change="reviewPage = 1">
        <el-radio-button value="project">本项目所选月（{{ source.review.count }}）</el-radio-button>
        <el-radio-button value="source">全部原表（{{ source.review.source_count }}）</el-radio-button>
      </el-radio-group>
      <p v-if="reviewScope === 'source'" class="jc-muted">包含其他项目、往年记录和未能确认归属的收款。</p>
      <p v-else-if="source?.review && !reviewRows.length && data?.month" class="jc-muted">本项目 {{ monthLabel(data.month) }} 暂无待核对记录。</p>
      <p v-if="reviewCount > reviewRows.length" class="jc-muted">下方显示前 {{ reviewRows.length }} 项</p>
      <el-table v-if="reviewItems.length" :data="reviewItems" stripe max-height="330">
        <el-table-column label="来源" width="96">
          <template #default="{ row }">{{ sourceLabels[row.source] }}</template>
        </el-table-column>
        <el-table-column label="原表位置" min-width="118">
          <template #default="{ row }">{{ row.sheet }} · 第 {{ row.row }} 行</template>
        </el-table-column>
        <el-table-column label="核对事项" prop="message" min-width="150" />
      </el-table>
      <el-pagination v-if="reviewRows.length > 20" v-model:current-page="reviewPage"
        :page-size="20" :total="reviewRows.length" layout="prev, pager, next" />
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api from '@/api/client'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime, money } from '@/utils/format'
import XiyouOrderUpload from './XiyouOrderUpload.vue'

const props = defineProps({ projectId: Number, active: Boolean })
const sourceLabels = { bank: '银行收款', qr: '二维码实收', xiyou: '西柚订单收入' }
const data = ref(null), month = ref(''), error = ref(''), loading = ref(false)
const sourcesOpen = ref(false), dayOpen = ref(false), day = ref(''), details = ref(null)
const schoolsOpen = ref(false), schoolQuery = ref('')
const detailLoading = ref(false), detailError = ref('')
const source = computed(() => data.value?.source)
const xiyouImport = computed(() => source.value?.xiyou_import)
const secondary = computed(() => data.value?.secondary_source || 'qr')
const secondaryLabel = computed(() => sourceLabels[secondary.value])
const schoolLabel = name => name || '未填写学校'
const receiptLabel = row => row.source === 'xiyou' ? schoolLabel(row.school_name) : row.project_label
const visibleSchools = computed(() => {
  const query = schoolQuery.value.trim().toLowerCase()
  return (data.value?.xiyou_schools || []).filter(row => schoolLabel(row.school_name).toLowerCase().includes(query))
})
const emptyText = computed(() => source.value?.synced_at || xiyouImport.value
  ? '该月份暂无项目日收入' : '等待企微收款原表同步')
const reviewPage = ref(1)
const reviewScope = ref('project')
function resetReview() {
  reviewPage.value = 1
  reviewScope.value = 'project'
}
const reviewRows = computed(() => source.value?.review?.[reviewScope.value === 'source' ? 'source_items' : 'items'] || [])
const reviewCount = computed(() => source.value?.review?.[reviewScope.value === 'source' ? 'source_count' : 'count'] || 0)
const reviewItems = computed(() => reviewRows.value.slice((reviewPage.value - 1) * 20, reviewPage.value * 20))
const warning = computed(() => error.value || source.value?.error || (source.value?.stale ? '企微检查延迟，当前显示上次同步数据' : ''))
const monthLabel = value => value.slice(0, 4) + ' 年 ' + Number(value.slice(5)) + ' 月'
const endpoint = computed(() => '/operations/' + props.projectId + '/income/daily-receipts')
let reportRequest = 0, detailRequest = 0

async function load(quiet = false) {
  const id = ++reportRequest
  if (!props.active) {
    loading.value = false
    return
  }
  if (!quiet) loading.value = true
  try {
    const result = await api.get(endpoint.value, { month: month.value || undefined }, { silent: true })
    if (id !== reportRequest) return
    data.value = result
    error.value = ''
  } catch (err) {
    if (id === reportRequest) error.value = err.message || '暂时无法读取日收入'
  } finally {
    if (id === reportRequest) loading.value = false
  }
}

watch(() => props.projectId, () => {
  data.value = null
  month.value = ''
  dayOpen.value = schoolsOpen.value = sourcesOpen.value = false
  clearDay()
})
watch(() => [props.projectId, props.active, month.value], () => load(), { immediate: true })
watch(() => [props.active, source.value?.retry_at], ([active, retryAt], _, cleanup) => {
  if (!active || !retryAt) return
  const timer = setInterval(() => {
    if (!document.hidden && !loading.value) load(true)
  }, 60000)
  cleanup(() => clearInterval(timer))
})
onBeforeUnmount(() => { reportRequest++; detailRequest++ })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active && !loading.value })

function selectMonth(value) {
  month.value = value
}

function reloadAfterUpload(result) {
  const period = result.last_date?.slice(0, 7) || ''
  if (month.value === period) load()
  else month.value = period
}

const chartDays = computed(() => [...(data.value?.days || [])].reverse())
const chart = computed(() => ({
  animation: false,
  legend: { data: [sourceLabels.bank, secondaryLabel.value], left: 0 },
  tooltip: { trigger: 'axis', valueFormatter: value => money(value) },
  grid: { left: 70, right: 18, top: 38, bottom: 27 },
  xAxis: { type: 'category', data: chartDays.value.map(item => item.date.slice(5)), axisLabel: { hideOverlap: true } },
  yAxis: { type: 'value', axisLabel: { formatter: value => Math.abs(value) >= 10000 ? value / 10000 + ' 万' : value } },
  series: [['bank', '#284989'], [secondary.value, '#379283']].map(([key, color]) => ({
    name: sourceLabels[key], type: 'bar', stack: 'received', barMaxWidth: 30, itemStyle: { color },
    data: chartDays.value.map(item => Number(item[key])),
  })),
}))

function pickChartDay(event) {
  const item = chartDays.value[event.dataIndex]
  if (item) showDay(item.date)
}

async function loadDetails(page) {
  const id = ++detailRequest
  detailLoading.value = true
  detailError.value = ''
  try {
    const result = await api.get(endpoint.value, { month: day.value.slice(0, 7), day: day.value, page }, { silent: true })
    if (id === detailRequest) details.value = result.details
  } catch (err) {
    if (id === detailRequest) detailError.value = err.message || '暂时无法读取当日明细'
  } finally {
    if (id === detailRequest) detailLoading.value = false
  }
}

function showDay(value) {
  day.value = value
  details.value = null
  dayOpen.value = true
  loadDetails(1)
}

function clearDay() {
  detailRequest += 1
  details.value = null
}
</script>

<style scoped>
.daily-income { display: grid; gap: 14px; }
.daily-income h3 { margin: 2px 0; font-size: 18px; }
.daily-income header p { margin: 5px 0 0; }
.daily-controls { gap: 8px; }
.daily-month { width: 134px; }
.daily-metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.daily-metric, .daily-chart { background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: 9px; padding: 14px; }
.daily-metric { display: grid; align-content: start; gap: 6px; color: var(--jc-ink-2); }
.daily-metric.primary { border-color: var(--jc-brand-100); background: var(--jc-brand-50); }
.daily-metric strong { color: var(--jc-ink); font-size: clamp(17px, 2.6vw, 28px); font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.daily-metric small { color: var(--jc-ink-3); }
.daily-school-action { justify-self: start; }
.school-month { margin: 0 0 10px; }
.daily-sources { margin: 0; padding-left: 20px; }
.daily-sources li + li { margin-top: 6px; }
@media (max-width: 600px) {
  .daily-metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; }
  .daily-metric.primary { grid-column: 1 / -1; }
  .daily-metric, .daily-chart { padding: 10px; }
}
</style>
