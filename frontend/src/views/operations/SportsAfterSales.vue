<template>
  <section v-loading="loading" class="after-sales" aria-label="售后处理登记">
    <header class="source-line">
      <div>
        <h2>{{ source?.title || '跳绳问题汇总' }}</h2>
        <div v-if="source" class="source-meta">
          <span :class="['signal', { stale: source.stale }]">{{ source.stale ? '待同步' : '已核对' }}</span>
          <span v-if="source.revision">企微版本 {{ source.revision }}</span>
          <span v-if="source.source_checked_at">核对于 {{ datetime(source.source_checked_at) }}</span>
          <span>每 {{ source.poll_minutes / 60 }} 小时{{ source.replica ? '从主站' : '自动' }}同步</span>
        </div>
      </div>
      <div class="actions">
        <el-button v-if="source?.url" tag="a" :href="source.url" target="_blank" rel="noopener noreferrer" :icon="Link">企微原表</el-button>
        <el-button v-if="source?.can_sync" :icon="Refresh" :loading="syncing" @click="sync">立即同步</el-button>
        <el-button v-else :icon="Refresh" @click="load()">刷新</el-button>
      </div>
    </header>
    <el-alert v-if="warning" :title="warning" show-icon type="warning" :closable="false" />
    <template v-if="report">
      <div class="metrics" aria-live="polite">
        <div class="metric primary">
          <span>{{ scopeName }}登记量</span>
          <b class="current-count">{{ thousands(count) }} <small>条</small></b>
          <span>{{ filtered ? '占全年问题 ' + percent(count / report.total) : '1–12 月 · 共 ' + rows.length + ' 类问题' }}</span>
        </div>
        <div class="metric">
          <span>{{ month ? '较上月变化' : '月均登记量' }}</span>
          <b v-if="month">{{ delta == null ? '—' : (delta > 0 ? '+' : '') + delta }} <small v-if="delta != null">条</small></b>
          <b v-else>{{ average }} <small>条</small></b>
          <span>{{ month ? (month === 1 ? '年内首月，无上月数据' : '上月 ' + series[month - 2] + ' 条') : '按全年 12 个月计算' }}</span>
        </div>
        <button class="metric jump" :disabled="!peak.value" @click="pickMonth(peak.month)">
          <span>{{ category ? shortName(category) : '全年' }}高峰 <el-icon><TopRight /></el-icon></span>
          <b>{{ peak.value ? peak.month : '—' }} <small v-if="peak.value">月</small></b>
          <span>{{ peak.value ? peak.value + ' 条 · ' + (category ? '占该类全年 ' : '占全年 ') + percent(peak.value / yearly) : '全年无登记' }}</span>
        </button>
        <button class="metric jump" :disabled="!leader.value" @click="pickCategory(leader)">
          <span>{{ month ? month + ' 月' : '全年' }}主要问题 <el-icon><TopRight /></el-icon></span>
          <b class="leader">{{ leader.value ? shortName(leader) : '—' }}</b>
          <span>{{ leader.value ? leader.value + ' 条 · 占比 ' + percent(leader.ratio) : '本月无登记' }}</span>
        </button>
      </div>

      <div class="plots">
        <section class="plot">
          <header>
            <h3>月度趋势 <small>条</small></h3>
            <el-select v-model="categoryId" placeholder="全部类别" clearable :value-on-clear="null" aria-label="趋势图问题类别">
              <el-option v-for="row in rows" :key="row.label" :value="row.label" :label="shortName(row)" />
            </el-select>
          </header>
          <Chart :option="option" height="257px" @click="point => pickMonth(point.dataIndex + 1)" />
          <div class="plot-caption">
            <span class="average">月均 {{ average }} 条</span>
            <span>点击柱形查看当月分布</span>
          </div>
        </section>
        <section class="plot">
          <header>
            <h3>问题分布 <small>{{ rows.length }} 类</small></h3>
            <el-select v-model="month" placeholder="全年" clearable :value-on-clear="null" aria-label="问题分布月份">
              <el-option v-for="m in 12" :key="m" :value="m" :label="m + ' 月'" />
            </el-select>
          </header>
          <div class="ranking">
            <button v-for="row in ranked" :key="row.label" :title="row.label" :aria-pressed="row.label === categoryId"
              @click="pickCategory(row)">
              <span>{{ shortName(row) }}</span>
              <span class="track"><i :style="{ width: (leader.value ? 100 * row.value / leader.value : 0) + '%' }" /></span>
              <b>{{ thousands(row.value) }}</b><span>{{ percent(row.ratio) }}</span>
            </button>
          </div>
        </section>
      </div>

      <div v-if="filtered" class="selection" aria-live="polite">
        <el-tag v-if="month" closable @close="month = null">{{ month }} 月</el-tag>
        <el-tag v-if="category" closable @close="categoryId = null">{{ category.label }}</el-tag>
        <strong>{{ thousands(count) }} 条</strong>
        <span v-if="category && month">占当月 {{ percent(periodTotal ? count / periodTotal : null) }} · 占该类全年 {{ percent(yearly ? count / yearly : null) }}</span>
        <el-button link type="primary" @click="reset">清除筛选</el-button>
      </div>
      <AfterSalesMatrix :rows="rows" :report="report" :month="month" :category-id="categoryId"
        @month="pickMonth" @category="pickCategory" @cell="pickCell" />
    </template>
    <el-empty v-else-if="!loading && !warning" description="等待首次同步企微汇总" :image-size="80" />
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Link, Refresh, TopRight } from '@element-plus/icons-vue'
import api from '@/api/client'
import { datetime, percent, thousands } from '@/utils/format'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import AfterSalesMatrix from './AfterSalesMatrix.vue'

const props = defineProps({ projectId: Number, active: Boolean })
const endpoint = computed(() => '/operations/' + props.projectId + '/after-sales')
const data = shallowRef(null), loading = ref(false), syncing = ref(false), error = ref('')
const source = computed(() => data.value?.source)
const report = computed(() => data.value?.report)
const warning = computed(() => {
  const message = error.value || source.value?.last_error || (source.value?.stale && report.value ? '本次同步已超时' : '')
  return message && report.value ? message + '。当前展示 ' + datetime(source.value.synced_at) + ' 同步的完整数据。' : message
})

const month = ref(null), categoryId = ref(null)
const rows = computed(() => (report.value?.categories || []).map(row => ({
  ...row, name: row.label.split(/[（(]/)[0].trim(),
})))
const shortName = row => row.name || row.label
const category = computed(() => rows.value.find(row => row.label === categoryId.value))
const filtered = computed(() => !!month.value || !!category.value)
const scopeName = computed(() => (month.value ? month.value + ' 月' : '全年') + (category.value ? ' · ' + shortName(category.value) : ''))
const series = computed(() => category.value?.values || report.value.monthly)
const yearly = computed(() => category.value?.total ?? report.value.total)
const count = computed(() => month.value ? series.value[month.value - 1] : yearly.value)
const periodTotal = computed(() => month.value ? report.value.monthly[month.value - 1] : report.value.total)
const average = computed(() => (yearly.value / 12).toFixed(1))
const delta = computed(() => month.value > 1 ? count.value - series.value[month.value - 2] : null)
const peak = computed(() => {
  const value = Math.max(...series.value)
  return { value, month: series.value.indexOf(value) + 1 }
})
const ranked = computed(() => rows.value.map(row => {
  const value = month.value ? row.values[month.value - 1] : row.total
  return { ...row, value, ratio: month.value ? (periodTotal.value ? value / periodTotal.value : null) : row.share }
}).sort((a, b) => b.value - a.value || a.index - b.index))
const leader = computed(() => ranked.value[0])
function pickMonth(m) { month.value = month.value === m ? null : m }
function pickCategory(row) { categoryId.value = categoryId.value === row.label ? null : row.label }
function reset() { categoryId.value = null; month.value = null }
function pickCell(row, m) {
  if (categoryId.value === row.label && month.value === m) return reset()
  categoryId.value = row.label
  month.value = m
}

const option = computed(() => ({
  animationDuration: 300,
  grid: { left: 8, right: 6, bottom: 10, top: 28, containLabel: true },
  tooltip: { trigger: 'axis', renderMode: 'richText', axisPointer: { type: 'shadow' }, valueFormatter: n => n + ' 条' },
  xAxis: { type: 'category', data: series.value.map((_, i) => i + 1 + '月'), axisLabel: { hideOverlap: true } },
  yAxis: { type: 'value', minInterval: 1, splitNumber: 4 },
  series: [{
    type: 'bar', name: category.value ? shortName(category.value) : '登记量', barMaxWidth: 34,
    label: { show: true, position: 'top', color: '#344663', fontSize: 12 },
    data: series.value.map((value, i) => ({
      value, itemStyle: { color: month.value ? (month.value === i + 1 ? '#1b3275' : '#cbd6ed')
        : value === peak.value && value ? '#1b3275' : '#7893c5', borderRadius: [4, 4, 0, 0] },
    })),
    markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: '#b0894f', type: 'dashed' },
      data: [{ yAxis: yearly.value / 12 }] },
  }],
}))

let requestId = 0
async function load(quiet = false) {
  if (!props.active) return
  const current = ++requestId
  loading.value = !quiet && !report.value
  try {
    const result = await api.get(endpoint.value, null, { silent: true })
    if (current !== requestId) return
    data.value = result
    if (!category.value) categoryId.value = null
    error.value = ''
  } catch (err) {
    if (current === requestId) {
      if ([40101, 40102, 40301, 40401].includes(err.code)) data.value = null
      error.value = err.message || '暂时无法读取售后汇总'
    }
  } finally { if (current === requestId) loading.value = false }
}
async function sync() {
  if (syncing.value) return
  syncing.value = true
  try {
    const result = await api.post(endpoint.value + '/sync', {}, { timeout: 120000 })
    ElMessage.success(result.message)
  } catch { /* 请求错误由客户端提示，下方读取保留的快照。 */ }
  finally { await load(true); syncing.value = false }
}
watch(() => props.active, active => { if (active) load() }, { immediate: true })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active && !syncing.value })
onBeforeUnmount(() => { requestId++ })
</script>

<style scoped>
.after-sales { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; color: var(--jc-ink); font-variant-numeric: tabular-nums; }
h2, h3 { margin: 0; font-weight: 650; }
h2 { font-size: 19px; }
h3 { font-size: 15px; }
h3 small { margin-left: 4px; font-size: 12px; color: var(--jc-ink-3); font-weight: 400; }
button:where(:not(.el-button)) { font: inherit; color: inherit; background: transparent; padding: 0; border: 0; }
button:not(:disabled, .el-button) { cursor: pointer; }
header, .source-meta, .selection, .actions, .plot-caption { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
header, .plot-caption { justify-content: space-between; }
.actions :deep(.el-button) { margin: 0; text-decoration: none; }
.source-meta, .plot-caption { font-size: 12px; color: #687385; margin-top: 6px; gap: 5px 14px; }
.signal { display: inline-flex; align-items: center; gap: 6px; color: var(--jc-up); }
.signal::before { content: ''; background: currentColor; width: 7px; height: 7px; border-radius: 50%; }
.signal.stale { color: var(--jc-warn); }
.metrics, .plots { display: grid; gap: 14px; }
.metrics { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.metric, .plot { border: 1px solid var(--jc-line); border-radius: var(--jc-radius); padding: 16px 18px; min-width: 0; }
.metric { display: grid; gap: 5px; text-align: left; align-content: space-between; background: #fbfcff; border-color: #e0e6f0; }
.metric span { font-size: 12px; color: #606f84; overflow-wrap: anywhere; }
.metric span:first-child { display: flex; align-items: center; justify-content: space-between; gap: 4px; font-weight: 500; font-size: 13px; }
.metric b { font-size: 28px; line-height: 1.32; color: var(--jc-brand); overflow-wrap: anywhere; }
.metric b.leader { font-size: 22px; }
.metric small { font-size: 13px; font-weight: 500; }
.primary { background: var(--jc-brand); border-color: var(--jc-brand); }
.primary span { color: #e0e7fc; }
.primary b { color: white; }
.jump:not(:disabled):hover { border-color: #8fa5cb; background: var(--jc-brand-50); }
.plots { grid-template-columns: minmax(0, 1.35fr) minmax(340px, 1fr); }
.plot { display: flex; flex-direction: column; }
.plot header { margin-bottom: 10px; }
.plot .el-select { width: 139px; }
.plot-caption { margin-top: auto; }
.average::before { content: ''; display: inline-block; width: 20px; border-top: 2px dashed #b0894f; vertical-align: middle; margin-right: 6px; }
.ranking { display: grid; flex: 1; }
.ranking button { display: grid; grid-template-columns: 90px 1fr 38px 53px; align-items: center; gap: 8px; padding: 3px 5px; min-height: 25px; border-radius: 5px; text-align: right; font-size: 12px; color: #606b80; }
.ranking button span:first-child { text-align: left; color: var(--jc-ink); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ranking button b { color: var(--jc-ink); }
.ranking button:hover, .ranking button[aria-pressed=true] { background: var(--jc-brand-50); }
.ranking button[aria-pressed=true] span:first-child { color: var(--jc-brand); font-weight: 650; }
.track { background: #edf1f7; height: 8px; border-radius: 3px; overflow: hidden; }
.track i { display: block; height: 100%; border-radius: inherit; background: #7893c5; }
.ranking button:first-child .track i, .ranking button[aria-pressed=true] .track i { background: var(--jc-brand); }
.selection { font-size: 13px; border-radius: 8px; padding: 10px 14px; background: #f3f6fc; color: var(--jc-brand); }
.selection .el-button { margin-left: auto; }
.selection :deep(.el-tag) { white-space: normal; height: auto; min-height: 24px; padding-block: 4px; line-height: 1.5; }
@media (max-width: 1150px) {
  .plots { grid-template-columns: minmax(0, 1fr); }
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 600px) {
  .metrics { gap: 8px; }
  .metric, .plot { padding: 12px 10px; }
  .metric b { font-size: 23px; }
  .metric b.leader { font-size: 18px; }
  .metric span:first-child, .plot-caption { font-size: 12px; }
  .plot .el-select { width: 120px; }
  .ranking button { min-height: 32px; grid-template-columns: 82px 1fr 32px 45px; gap: 5px; }
}
</style>
