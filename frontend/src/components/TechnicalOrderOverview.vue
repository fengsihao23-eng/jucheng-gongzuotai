<template>
  <div class="order-overview" v-loading="loading">
    <section class="summary-grid" aria-label="月度工单概览">
      <component v-for="card in summary" :key="card.label" :is="card.filter && report ? 'button' : 'article'"
                 :type="card.filter && report ? 'button' : undefined" class="summary-card jc-card" :class="card.tone"
                 :aria-label="card.filter && report ? `查看${card.label} ${card.value} 张` : undefined"
                 @click="card.filter && report && emit('inspect', card.filter)">
        <div class="summary-top">
          <span class="summary-icon"><el-icon><component :is="card.icon" /></el-icon></span>
          <el-icon v-if="card.filter && report" class="summary-arrow"><ArrowRight /></el-icon>
        </div>
        <span class="summary-label">{{ card.label }}</span>
        <div class="summary-value jc-num">{{ card.value }}<small v-if="card.unit">{{ card.unit }}</small></div>
        <span class="summary-note">{{ card.note }}</span>
      </component>
    </section>

    <div class="analysis-grid">
      <section class="jc-card analysis-panel" aria-labelledby="orders-trend-title">
        <div class="analysis-heading">
          <div>
            <h2 id="orders-trend-title">工单量趋势</h2>
            <p v-if="activity.length">{{ orderDayLabel(activity[0].day) }}–{{ orderDayLabel(activity.at(-1).day) }} · 点击柱形查工单</p>
          </div>
          <div class="trend-legend" aria-label="图例">
            <span v-for="series in trendSeries" :key="series.key"><i :style="{ background: series.color }" />{{ series.label }}</span>
          </div>
        </div>
        <Chart v-if="hasActivity" class="orders-trend" :option="trendOption" height="246px" @click="inspectDay" />
        <p v-else class="analysis-empty">该月暂无工单提交或完成</p>
      </section>

      <section class="jc-card analysis-panel distribution" aria-labelledby="orders-distribution-title">
        <div class="analysis-heading">
          <h2 id="orders-distribution-title">工单分布</h2>
          <el-button v-if="report?.service_matrix" :icon="Grid" size="small" @click="emit('matrix')">交叉统计</el-button>
        </div>
        <div class="distribution-controls">
          <el-radio-group v-model="dimension" size="small" aria-label="工单分布维度">
            <el-radio-button value="project">所属项目</el-radio-button>
            <el-radio-button value="content">售后内容</el-radio-button>
          </el-radio-group>
          <el-select v-model="metric" class="metric-select" size="small" aria-label="工单分布口径">
            <el-option v-for="option in orderMetrics" :key="option.key" :label="option.label" :value="option.key" />
          </el-select>
        </div>
        <ul v-if="distribution.length" class="distribution-list" :aria-label="`${activeMetric.label}的工单分布`">
          <li v-for="row in distribution" :key="row.name">
            <button type="button" class="distribution-row" :aria-label="`${row.name} ${activeMetric.label} ${row.count} 张`"
                    @click="inspectCategory(row.name)">
              <span class="category-name">{{ row.name }}</span>
              <span class="category-value jc-num">{{ row.count }} <small>张</small></span>
              <span class="category-track" aria-hidden="true"><i :style="{ width: `${row.count / distribution[0].count * 100}%` }" /></span>
            </button>
          </li>
        </ul>
        <p v-else class="analysis-empty distribution-empty">该口径下暂无工单</p>
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowRight, CircleCheck, Clock, Grid, Stopwatch, Tickets } from '@element-plus/icons-vue'
import { orderDayLabel, orderMetrics } from '@/utils/technicalOrders'
import { formatWorkOrderRate } from '@/views/technicalOrderPerformance'

const props = defineProps({ report: Object, loading: Boolean })
const emit = defineEmits(['inspect', 'matrix'])

const summary = computed(() => {
  const totals = props.report?.totals
  const status = props.report?.status_counts
  const waiting = status?.waiting ?? 0
  const inProgress = status?.in_progress ?? 0
  return [
    { label: '本月提交', value: totals?.order_count ?? '—', note: `已接单 ${totals?.accepted_count ?? '—'} 张`, unit: '张',
      tone: 'orders-submitted', icon: Tickets, filter: { basis: 'submitted' } },
    { label: '当月完成', value: totals?.completed_count ?? '—', note: `跨月完成 ${totals?.carryover_completed_count ?? '—'} 张`, unit: '张',
      tone: 'orders-completed', icon: CircleCheck, filter: { basis: 'completed' } },
    { label: '待处理', value: totals ? waiting + inProgress : '—', unit: '张',
      note: `待接单 ${totals ? waiting : '—'} · 处理中 ${totals ? inProgress : '—'}`,
      tone: 'orders-pending', icon: Clock, filter: { basis: 'submitted', subset: 'pending' } },
    { label: '本月按时接单率', value: formatWorkOrderRate(totals?.response_rate),
      note: `${totals?.timely_response_count ?? '—'} / ${totals?.order_count ?? '—'} 张按时接单`,
      tone: 'orders-response', icon: Stopwatch },
  ]
})

const trendSeries = [
  { key: 'submitted', label: '提交', color: '#294485' },
  { key: 'completed', label: '完成', color: '#4e8c7b' },
]
const activity = computed(() => props.report?.daily_activity || [])
const hasActivity = computed(() => activity.value.some(day => day.submitted || day.completed))
const trendOption = computed(() => ({
  animation: false,
  aria: { enabled: true },
  color: trendSeries.map(item => item.color),
  grid: { left: 35, right: 12, top: 16, bottom: 34 },
  tooltip: {
    trigger: 'axis', confine: true, backgroundColor: '#ffffff', borderColor: '#dedfe6', borderWidth: 1,
    textStyle: { color: '#252d3e', fontSize: 12 }, valueFormatter: value => `${value} 张`,
    axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(41, 68, 133, 0.055)' } },
  },
  xAxis: {
    type: 'category', data: activity.value.map(day => orderDayLabel(day.day)), axisTick: { show: false },
    axisLine: { lineStyle: { color: '#dfe2ea' } },
    axisLabel: { color: '#606b7c', margin: 12, hideOverlap: true, fontSize: 11 },
  },
  yAxis: {
    type: 'value', minInterval: 1, splitNumber: 4, axisLabel: { color: '#606b7c', fontSize: 11 },
    axisLine: { show: false }, axisTick: { show: false }, splitLine: { lineStyle: { color: '#eaedf2', type: 'dashed' } },
  },
  series: trendSeries.map(series => ({
    name: series.label, type: 'bar', barMaxWidth: 24, barGap: '22%', data: activity.value.map(day => day[series.key]),
    itemStyle: { borderRadius: [4, 4, 0, 0] }, emphasis: { itemStyle: { opacity: 0.83 } },
  })),
}))

function inspectDay(event) {
  const entry = activity.value[event.dataIndex]
  const series = trendSeries[event.seriesIndex]
  if (entry && series && entry[series.key]) emit('inspect', { basis: series.key, day: entry.day })
}

const dimension = ref('project')
const metric = ref('completed_count')
const activeMetric = computed(() => orderMetrics.find(option => option.key === metric.value))
const distribution = computed(() => {
  const counts = new Map()
  const key = dimension.value === 'project' ? 'project_category' : 'service_content'
  const matrix = props.report?.service_matrix
  for (const cell of matrix?.cells || []) counts.set(cell[key], (counts.get(cell[key]) || 0) + cell[metric.value])
  const labels = dimension.value === 'project' ? matrix?.projects : matrix?.contents
  return (labels || []).map(name => ({ name, count: counts.get(name) || 0 }))
    .filter(row => row.count > 0).sort((a, b) => b.count - a.count)
})

function inspectCategory(name) {
  const { basis, subset } = activeMetric.value
  emit('inspect', { basis, subset, [dimension.value]: name })
}
</script>

<style scoped>
.order-overview { display: grid; gap: 16px; }
.summary-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
.summary-card { display: grid; justify-items: start; align-content: start; text-align: left; color: var(--jc-ink); padding: 15px 17px; min-width: 0; font: inherit; }
button.summary-card { cursor: pointer; }
button.summary-card:hover, button.summary-card:focus-visible { border-color: var(--jc-brand); }
.summary-top { width: 100%; display: flex; justify-content: space-between; align-items: center; }
.summary-icon { width: 33px; height: 33px; border-radius: 8px; display: grid; place-items: center; background: var(--metric-bg); color: var(--metric-ink); font-size: 17px; }
.summary-arrow { color: var(--jc-ink-3); }
.summary-label { margin-top: 11px; color: var(--jc-ink-2); font-size: 13px; font-weight: 600; }
.summary-value { margin-top: 3px; line-height: 1.22; font-size: clamp(25px, 2.6vw, 38px); font-weight: 700; letter-spacing: -.045em; overflow-wrap: anywhere; }
.summary-value small { margin-left: 5px; font-size: 12px; font-weight: 500; color: var(--jc-ink-3); letter-spacing: normal; }
.summary-note { margin-top: 6px; font-size: 12px; color: var(--jc-ink-3); }
.orders-submitted { --metric-bg: #edf1fa; --metric-ink: #294485; }
.orders-completed { --metric-bg: #e8f1eb; --metric-ink: #2d6855; border-color: #c6ddd0; background: #f9fcfa; }
.orders-completed .summary-value { color: #205b48; }
.orders-pending { --metric-bg: #f9efdb; --metric-ink: #8b5c17; }
.orders-response { --metric-bg: #edeff5; --metric-ink: #4f5f7d; }
.analysis-grid { display: grid; grid-template-columns: minmax(0, 1.56fr) minmax(0, 1fr); gap: 16px; }
.analysis-panel { min-width: 0; padding: 16px 18px 8px; }
.analysis-heading { display: flex; align-items: flex-start; flex-wrap: wrap; justify-content: space-between; gap: 8px; }
.analysis-heading h2 { margin: 0; font-size: 16px; font-weight: 650; }
.analysis-heading p { margin: 5px 0 0; color: var(--jc-ink-3); font-size: 12px; }
.trend-legend { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; color: var(--jc-ink-2); font-size: 12px; padding-top: 2px; }
.trend-legend span { display: flex; align-items: center; gap: 5px; }
.trend-legend i { display: inline-block; width: 9px; height: 9px; border-radius: 2px; }
.orders-trend { margin-top: 5px; }
.analysis-empty { margin: 0; min-height: 246px; display: grid; place-items: center; color: var(--jc-ink-3); font-size: 13px; }
.distribution-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 10px; margin: 10px 0 5px; }
.metric-select { width: 114px; }
.distribution-list { list-style: none; padding: 0 3px 0 0; margin: 0; max-height: 220px; overflow-y: auto; scrollbar-width: thin; scrollbar-color: #c9d3e4 transparent; }
.distribution-row { width: 100%; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 5px 9px; padding: 7px 4px; background: none; color: var(--jc-ink); text-align: left; border: 0; border-radius: 4px; cursor: pointer; font: inherit; font-size: 13px; }
.distribution-row:hover, .distribution-row:focus-visible { background: var(--jc-brand-50); }
.category-name { overflow-wrap: anywhere; }
.category-value { white-space: nowrap; font-weight: 650; }
.category-value small { font-weight: 400; color: var(--jc-ink-3); }
.category-track { grid-column: 1 / -1; height: 5px; border-radius: 3px; background: #ecf0f7; overflow: hidden; }
.category-track i { display: block; height: 100%; border-radius: inherit; background: #516da3; }
.distribution-empty { min-height: 186px; }
@media (max-width: 1050px) { .analysis-grid { grid-template-columns: 1fr; } }
@media (max-width: 720px) { .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; } }
@media (max-width: 520px) { .summary-card { padding: 12px; } .analysis-panel { padding-inline: 12px; } }
</style>
