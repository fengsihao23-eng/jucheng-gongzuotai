<template>
  <PerformanceSummaryCard label="运营项目业绩" action="查看各月明细" :value="amount(report?.summary.total)"
    :hint="report ? `${coverage}累计` : loading ? '正在读取业绩' : '查看同步状态'" :active="expanded"
    aria-haspopup="dialog" :aria-expanded="expanded" @click="expanded = true" />

  <el-dialog v-model="expanded" title="运营项目业绩" width="min(1560px, calc(100vw - 24px))" align-center append-to-body destroy-on-close>
    <div class="ops-performance" v-loading="loading">
      <el-alert v-if="error" type="error" :title="error" show-icon :closable="false" />
      <template v-else-if="source">
        <div v-if="report" class="performance-summary">
          <div>
            <span class="jc-muted jc-small">{{ coverage }}累计</span>
            <div class="jc-num summary-value">{{ amount(report.summary.total) }} <small>元</small></div>
          </div>
          <div class="latest-month">
            <span class="jc-muted jc-small">{{ latestMonth }} 月业绩</span>
            <div class="jc-num month-value">{{ amount(report.summary.amounts.at(-1)) }} <small>元</small></div>
          </div>
        </div>
        <p v-else class="jc-muted">{{ source.enabled ? '等待首次同步微盘累计业绩表。' : '暂未启用微盘业绩同步。' }}</p>
        <div class="source-details jc-row wrap jc-small jc-muted">
          <span v-if="source.title">{{ source.title }} · {{ source.sheet }}</span>
          <span v-if="source.synced_at">最近更新 {{ datetime(source.synced_at) }}</span>
          <span v-if="source.enabled">每 {{ source.poll_minutes / 60 }} 小时检查</span>
        </div>
        <el-alert v-if="source.authorization_required || source.stale" class="mt-12" type="warning" show-icon :closable="false"
          :title="source.last_error || '最近一次同步尚未完成，当前显示已同步的数据。'">
          <WecomAuthorizationAction v-if="source.authorization_required" :source="source" urgent show-retry
            :loading="syncing" @retry="syncNow" />
        </el-alert>

        <div v-if="report" class="performance-detail mt-16">
          <div class="detail-tools jc-row wrap">
            <span class="jc-small jc-muted">{{ coverage }} · 金额单位为元</span>
            <el-select v-model="month" class="month-select" aria-label="运营项目业绩月份" :empty-values="[null, undefined]">
              <el-option label="全部月份" value="" />
              <el-option v-for="value in report.months" :key="value" :label="`${value} 月`" :value="value" />
            </el-select>
          </div>
          <el-table :data="[report.summary, ...report.projects]" row-key="name" :row-class-name="rowClass"
            aria-label="运营项目各月业绩" scrollbar-always-on>
            <el-table-column prop="name" label="运营项目" :width="month ? 108 : 138" fixed="left" />
            <el-table-column v-for="value in displayMonths" :key="value" :label="`${value} 月`" :min-width="month ? 94 : 106" align="right">
              <template #default="{ row }"><span class="jc-num">{{ amount(row.amounts[value - 1]) }}</span></template>
            </el-table-column>
            <el-table-column label="累计合计" :min-width="month ? 107 : 124" align="right">
              <template #default="{ row }"><span class="jc-num">{{ amount(row.total) }}</span></template>
            </el-table-column>
          </el-table>
        </div>
      </template>
    </div>
    <template #footer>
      <el-button v-if="error" @click="load()">重新读取</el-button>
      <el-button v-if="source?.can_sync" :loading="syncing" @click="syncNow">检查业绩表更新</el-button>
      <el-button @click="expanded = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import PerformanceSummaryCard from '@/components/PerformanceSummaryCard.vue'
import { announceBusinessChange, AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime } from '@/utils/format'

const endpoint = '/business-workbook/contracts/operations-performance'
const data = ref(null), loading = ref(false), error = ref(''), syncing = ref(false)
const expanded = ref(false), month = ref('')
const report = computed(() => data.value?.report)
const source = computed(() => data.value?.source)
const latestMonth = computed(() => report.value?.months.at(-1))
const coverage = computed(() => `${report.value.year} 年 1–${latestMonth.value} 月`)
const displayMonths = computed(() => month.value ? [month.value] : report.value?.months || [])
const wholeYuan = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 })
const amount = value => {
  const yuan = Number(value)
  return Number.isFinite(yuan) && yuan !== 0 ? wholeYuan.format(yuan) : '—'
}
const rowClass = ({ rowIndex }) => rowIndex === 0 ? 'ops-performance-total' : ''
let request = 0

async function load(quiet = false) {
  const current = ++request
  if (!quiet) loading.value = true
  try {
    const result = await api.get(endpoint, undefined, { silent: true })
    if (current !== request) return
    const newMonths = result.report?.months || []
    if (month.value && !newMonths.includes(month.value)) month.value = ''
    data.value = result
    error.value = ''
  } catch (err) {
    if (current === request && (!quiet || !data.value || [40101, 40301].includes(err.code))) {
      error.value = err.message || '暂时无法读取运营项目业绩，请刷新后重试。'
    }
  } finally {
    if (current === request) loading.value = false
  }
}

async function syncNow() {
  if (syncing.value) return
  syncing.value = true
  try {
    const result = await api.post(endpoint + '/sync', {}, { timeout: 240000 })
    ElMessage.success(result.message)
    announceBusinessChange()
  } catch { /* Keep the previous snapshot visible while reporting the sync error. */ }
  finally { await load(); syncing.value = false }
}

onMounted(() => load())
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => !loading.value && !syncing.value })
onBeforeUnmount(() => { request++ })
</script>

<style scoped>
.ops-performance { min-height: 50px; }
.performance-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 14px 30px; }
.summary-value { margin-top: 4px; font-size: clamp(22px, 2.5vw, 30px); font-weight: 650; }
.month-value { margin-top: 4px; font-size: 19px; font-weight: 600; }
.summary-value small, .month-value small { font-size: 12px; font-weight: 400; }
.latest-month { border-left: 1px solid var(--jc-line); padding-left: 24px; }
.source-details { margin-top: 9px; gap: 6px 14px; overflow-wrap: anywhere; }
.mt-12 { margin-top: 12px; }
.detail-tools { justify-content: space-between; gap: 8px; margin: 0 0 8px; }
.month-select { width: 136px; }
:deep(.ops-performance-total td) { font-weight: 650; background: var(--jc-brand-50, #eef1f8); }
@media (max-width: 680px) {
  .latest-month { padding-left: 14px; }
}
</style>
