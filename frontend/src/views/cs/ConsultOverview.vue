<!-- C1 日常咨询记录（菜单名：日常咨询总汇）。
     顶部数据更新时间/错误提示 → 统计时间筛选条 → 5 张指标卡（待处理可下钻）→
     年度柱状图 + 本月会话渠道构成（环形）+ 咨询所属项目统计（饼图）→ 问题咨询详细记录表。
     全部数据来自同一份日常咨询记录表（cs_consult_record），只读展示（PRD 4.1）。 -->
<template>
  <div class="jc-page cs-proto" v-loading="loading">
    <PageHeader title="日常咨询记录" desc="客服每天接待的咨询记录，自动同步自企业微信共享盘的在线表格，只读展示。">
      <div v-if="summary.sync?.last_error" class="sync-error">{{ summary.sync.last_error }}</div>
      <span v-else-if="summary.sync?.synced_at" class="jc-muted jc-small">数据更新于 {{ datetime(summary.sync.synced_at) }}</span>
    </PageHeader>

    <PeriodFilter :years="summary.years" @change="onPeriod" />

    <div class="jc-grid c5">
      <Kpi label="当日咨询数量" :value="thousands(kpi.today)" hint="始终是今天" />
      <Kpi label="本月咨询数量" :value="thousands(kpi.month)" hint="随统计时间变化" />
      <Kpi label="年度累计咨询数量" :value="thousands(kpi.year)" hint="所选年份合计" />
      <Kpi label="累计咨询数量" :value="thousands(kpi.total)" hint="全部年份合计" />
      <Kpi label="待处理问题数量" :value="thousands(kpi.pending)" hint="点击查看未完成明细"
           :to="{ path: '/service/consult', query: { ...route.query, pending: 1 } }" />
    </div>

    <div class="jc-grid c2 mt-16 chart-zone">
      <Panel title="年度累计咨询数量" :sub="`${year} 年 1-12 月（柱顶数字为咨询条数）`">
        <Chart :option="monthlyOption" height="320px" :empty="!summary.monthly?.length" />
      </Panel>
      <div class="jc-stack pies">
        <Panel title="本月会话渠道构成（%）" :sub="`${year} 年 ${month} 月`">
          <div class="pie-row">
            <Chart :option="channelOption" height="150px" :empty="!summary.channels?.length" />
            <div class="legend">
              <div v-for="(c, i) in summary.channels" :key="c.name" class="legend-item">
                <i class="dot" :style="{ background: PROTO_PALETTE[i % PROTO_PALETTE.length] }" />
                <span class="legend-name jc-ellipsis">{{ c.name }}</span>
                <span class="legend-val jc-num">{{ percent(c.ratio, 1) }}</span>
              </div>
              <div v-if="!summary.channels?.length" class="jc-muted jc-small">暂无数据</div>
            </div>
          </div>
        </Panel>
        <Panel title="咨询所属项目统计（%）" :sub="`统计范围与渠道构成相同（${year} 年 ${month} 月）`">
          <div class="pie-row">
            <Chart :option="projectOption" height="150px" :empty="!summary.projects?.length" />
            <div class="legend">
              <div v-for="(p, i) in summary.projects" :key="p.name" class="legend-item">
                <i class="dot" :style="{ background: PROTO_PALETTE[i % PROTO_PALETTE.length] }" />
                <span class="legend-name jc-ellipsis">{{ p.name }}</span>
                <span class="legend-val jc-num">{{ percent(p.ratio, 1) }}</span>
              </div>
              <div v-if="!summary.projects?.length" class="jc-muted jc-small">暂无数据</div>
            </div>
          </div>
        </Panel>
      </div>
    </div>

    <Panel class="mt-16" title="问题咨询详细记录" :sub="`显示范围：${year} 年 ${month} 月，按填写时间从新到旧`">
      <el-table :data="records" v-loading="recordsLoading">
        <el-table-column align="center" prop="customer_name" label="客户昵称" min-width="110" show-overflow-tooltip />
        <el-table-column align="center" prop="source_text" label="咨询来源" min-width="160" show-overflow-tooltip />
        <el-table-column align="center" label="所属项目" min-width="100" show-overflow-tooltip>
          <template #default="{ row }">{{ row.project_name || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" prop="problem_type" label="问题类型" min-width="100" show-overflow-tooltip />
        <el-table-column align="center" label="填写时间" width="110">
          <template #default="{ row }">{{ row.filled_at ? date(row.filled_at) : row.filled_raw }}</template>
        </el-table-column>
        <el-table-column align="center" prop="description" label="问题描述" min-width="200" show-overflow-tooltip />
        <el-table-column align="center" label="负责人" width="90">
          <template #default="{ row }">{{ row.owner_name || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="进度情况" width="100">
          <template #default="{ row }"><StatusPill :text="row.progress || '未处理'" :tone="pillTone(row.progress)" /></template>
        </el-table-column>
      </el-table>
      <div class="jc-row between mt-16">
        <span class="jc-muted jc-small">问题描述为内部归纳记录，请勿直接复制粘贴客户原话</span>
        <el-pagination background layout="total, prev, pager, next" :total="recordsTotal"
                       :page-size="20" :current-page="page" @current-change="loadRecords" />
      </div>
    </Panel>

    <PendingRecordsDialog v-model="pendingOpen" @closed="clearPending" />
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'
import api from '@/api/client'
import { date, datetime, percent, thousands } from '@/utils/format'
import { baseGrid } from '@/utils/chart'
// 原型四色（仅本页图表使用，不改全局色板，不影响其他模块）
const PROTO_PALETTE = ['#1d4ed8', '#22a85b', '#60a5fa', '#f5a623']
import PeriodFilter from './PeriodFilter.vue'
import PendingRecordsDialog from './PendingRecordsDialog.vue'

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const recordsLoading = ref(false)
const summary = ref({})
const records = ref([])
const recordsTotal = ref(0)
const page = ref(1)
const pendingOpen = ref(false)

const kpi = computed(() => summary.value.kpi || {})
const year = computed(() => period.value.year)
const month = computed(() => period.value.month)
const period = ref({ year: dayjs().year(), month: dayjs().month() + 1 })

const monthlyOption = computed(() => ({
  grid: baseGrid({ top: 36, bottom: 4 }),
  tooltip: { trigger: 'axis' },
  xAxis: { type: 'category', data: Array.from({ length: 12 }, (_, i) => `${i + 1}月`) },
  yAxis: { type: 'value', minInterval: 1 },
  series: [{
    name: '咨询条数', type: 'bar',
    data: (summary.value.monthly || []).map((value, i) => ({
      value,
      itemStyle: { color: i + 1 === month.value ? '#2f6ce5' : '#7ea6e8' },
      label: { show: true, position: 'top', color: i + 1 === month.value ? '#2f6ce5' : '#8a94a6', fontSize: 11 },
    })),
    barMaxWidth: 26,
  }],
}))

const pieOption = (items) => ({
  tooltip: { trigger: 'item', formatter: '{b}: {c} 条（{d}%）' },
  series: [{
    type: 'pie', radius: ['42%', '66%'], center: ['50%', '50%'],
    data: (items || []).map((item, i) => ({
      name: item.name, value: item.count,
      itemStyle: { color: PROTO_PALETTE[i % PROTO_PALETTE.length] },
    })),
    label: { show: false }, labelLine: { show: false },
    emptyCircleStyle: { color: '#efece5' },
  }],
})
const channelOption = computed(() => pieOption(summary.value.channels))
const projectOption = computed(() => pieOption(summary.value.projects))

const pillTone = (progress) => (progress === '已解决' ? 'up' : progress === '处理中' ? 'warn' : '')

async function loadSummary() {
  loading.value = true
  try {
    summary.value = await api.get('/cs-workbench/consult/summary', { year: period.value.year, month: period.value.month })
  } finally {
    loading.value = false
  }
}

async function loadRecords(p = 1) {
  page.value = p
  recordsLoading.value = true
  try {
    const result = await api.get('/cs-workbench/consult/records',
      { year: period.value.year, month: period.value.month, page: p, page_size: 20 })
    records.value = result.items
    recordsTotal.value = result.total
  } finally {
    recordsLoading.value = false
  }
}

function onPeriod({ year: y, month: m }) {
  period.value = { year: y, month: m }
  loadSummary()
  loadRecords(1)
}

function clearPending() {
  const query = { ...route.query }
  delete query.pending
  router.replace({ path: route.path, query })
}

watch(() => route.query.pending, (value) => { pendingOpen.value = value === '1' }, { immediate: true })

onMounted(() => {
  loadSummary()
  loadRecords()
})
</script>

<style scoped>
.sync-error { font-size: 13px; color: #A23A2F; background: #FBEDEB; border: 1px solid #e2b8b3; border-radius: 6px; padding: 4px 10px; }
.chart-zone { align-items: stretch; }
.pies { display: flex; flex-direction: column; gap: 14px; }
.pie-row { display: flex; align-items: center; gap: 8px; }
.pie-row .chart-wrap { flex: 1.3; min-width: 0; }
.legend { flex: 1; min-width: 130px; display: flex; flex-direction: column; gap: 7px; padding-left: 6px; }
.legend-item { display: flex; align-items: center; gap: 7px; font-size: 13px; color: var(--jc-ink-2); }
.legend-item .dot { width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; }
.legend-name { flex: 1; min-width: 0; }
.legend-val { color: var(--jc-ink); font-weight: 500; }
@media (max-width: 1100px) { .chart-zone { grid-template-columns: 1fr; } }
</style>

<!-- 原型视觉：仅作用于 .cs-proto 作用域，不影响其他页面与菜单 -->
<style src="./cs-proto.css"></style>
