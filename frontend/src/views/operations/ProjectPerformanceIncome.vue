<template>
  <section v-loading="loading" class="project-performance" aria-label="按月收入业绩">
    <header class="jc-row between wrap">
      <div><h3>项目月度业绩</h3><p v-if="source?.title" class="income-source">{{ source.title }} · {{ source.sheet }}</p></div>
      <span v-if="source?.synced_at" class="jc-small jc-muted">更新于 {{ datetime(source.synced_at) }} · 每 2 小时检查</span>
    </header>
    <el-alert v-if="error || source?.last_error" :title="error || source.last_error" type="warning" :closable="false" show-icon />
    <template v-if="report">
      <div class="income-cards">
        <div class="income-tile highlight"><span>{{ report.year }} 年 1–{{ report.months.at(-1) }} 月累计</span><b class="jc-num">{{ amount(report.summary.total) }} <small>元</small></b></div>
        <div class="income-tile"><span>{{ selectedMonth }} 月业绩</span><b class="jc-num">{{ amount(report.summary.amounts[selectedMonth - 1]) }} <small>元</small></b></div>
      </div>
      <section class="income-chart">
        <header class="jc-row between wrap">
          <strong>各月业绩</strong>
          <el-select v-model="selectedMonth" aria-label="查看业绩月份" class="month-control">
            <el-option v-for="month in report.months" :key="month" :value="month" :label="month + ' 月'" />
          </el-select>
        </header>
        <Chart :option="chart" height="214px" @click="pickMonth" />
      </section>
    </template>
    <el-empty v-else-if="!loading" :image-size="66" :description="source?.title ? '业绩原表暂无该项目的月度数据' : '等待企微运营项目业绩同步'" />
  </section>
</template>
<script setup>
import { computed, ref, watch } from 'vue'
import api from '@/api/client'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime, wholeYuanAmount as amount } from '@/utils/format'

const props = defineProps({ projectId: Number, active: Boolean })
const loading = ref(false), error = ref(''), data = ref(null), selectedMonth = ref(null)
const report = computed(() => data.value?.report)
const source = computed(() => data.value?.source)
let requestId = 0
async function load(quiet = false) {
  if (!props.active) return
  const current = ++requestId
  if (!quiet) loading.value = true
  try {
    const result = await api.get('/operations/' + props.projectId + '/income/operations-performance', undefined, { silent: true })
    if (current !== requestId) return
    const previous = report.value
    const months = result.report?.months || []
    if (!months.includes(selectedMonth.value) || previous?.year !== result.report?.year || selectedMonth.value === previous?.months.at(-1)) {
      selectedMonth.value = months.at(-1)
    }
    data.value = result
    error.value = ''
  } catch (err) { if (current === requestId) error.value = err.message || '暂时无法读取月度业绩' }
  finally { if (current === requestId) loading.value = false }
}
watch(() => [props.projectId, props.active], () => load(), { immediate: true })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active && !loading.value })
const chart = computed(() => ({
  animation: false, tooltip: { trigger: 'axis', valueFormatter: value => amount(value) + ' 元' },
  grid: { left: 64, right: 15, top: 16, bottom: 32 },
  xAxis: { type: 'category', data: report.value.months.map(month => month + ' 月'), axisLabel: { hideOverlap: true } },
  yAxis: { type: 'value', axisLabel: { formatter: value => Math.abs(value) >= 10000 ? value / 10000 + ' 万' : value } },
  series: [{ type: 'bar', barMaxWidth: 30, name: '月度业绩', data: report.value.months.map(month => ({
    value: Number(report.value.summary.amounts[month - 1]),
    itemStyle: { color: month === selectedMonth.value ? '#1b3275' : '#8fa5cb' },
  })) }],
}))
function pickMonth(event) {
  selectedMonth.value = report.value.months[event.dataIndex] ?? selectedMonth.value
}
</script>
<style scoped>
.project-performance { display: grid; gap: 14px; }
.project-performance h3 { margin: 2px 0; font-size: 18px; }
.income-source { margin: 5px 0 0; color: var(--jc-ink-3); font-size: 12px; overflow-wrap: anywhere; }
.income-cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.income-tile, .income-chart { background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: 9px; padding: 14px; }
.income-tile { display: grid; gap: 8px; color: var(--jc-ink-2); }
.income-tile.highlight { border-color: var(--jc-brand-100); background: var(--jc-brand-50); }
.income-tile b { font-size: clamp(20px, 3vw, 31px); font-weight: 700; color: var(--jc-ink); overflow-wrap: anywhere; }
.income-tile small { color: var(--jc-ink-3); font-size: 12px; font-weight: 400; }
.month-control { width: 110px; }
</style>
