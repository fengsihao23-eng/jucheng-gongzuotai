<!-- C2 校付通咨询总汇（R5/R6）。
     第一张指标卡名为「当日咨询数量」（R6 改名）；12 列明细表与原型一致。
     「待处理问题数量」卡片可点击，联动下方列表只显示待处理记录（处理状态非「已解决」，
     全部时间、总条数与卡片数字一致），再点一次恢复全部记录。
     数据来源：企业微信共享盘的共享 Excel 文件（一年一个工作表），同步机制与
     日常咨询记录相同，按列标题解析、整体替换当年数据，只读展示（PRD 4.2）。 -->
<template>
  <div class="jc-page cs-proto" v-loading="loading">
    <PageHeader title="校付通咨询总汇" desc="校付通业务的客户咨询与投诉。数据来自企业微信共享盘的共享 Excel 文件（一年一个工作表），自动同步，只读展示。">
      <div v-if="summary.sync?.last_error" class="sync-error">{{ summary.sync.last_error }}</div>
      <span v-else-if="summary.sync?.synced_at" class="jc-muted jc-small">数据更新于 {{ datetime(summary.sync.synced_at) }}</span>
    </PageHeader>

    <PeriodFilter :years="summary.years" @change="onPeriod" />

    <div class="jc-grid c5">
      <Kpi label="当日咨询数量" :value="thousands(kpi.today)" hint="按创建时间" />
      <Kpi label="本月咨询数量" :value="thousands(kpi.month)" hint="随统计时间变化" />
      <Kpi label="年度累计咨询数量" :value="thousands(kpi.year)" hint="所选年份合计" />
      <Kpi label="累计咨询数量" :value="thousands(kpi.total)" hint="全部年份合计" />
      <Kpi label="待处理问题数量" :value="thousands(kpi.pending)" :hint="pendingHint" :to="pendingTo" />
    </div>

    <Panel class="mt-16" :title="pendingMode ? '待处理问题记录' : '校付通咨询总汇'"
           :sub="pendingMode
             ? `处理状态非「已解决」的全部记录，共 ${recordsTotal} 条，按创建时间从新到旧`
             : `显示范围：${year} 年 ${month} 月，按创建时间从新到旧`">
      <el-table :data="records" v-loading="recordsLoading">
        <el-table-column align="center" prop="complaint_type" label="投诉类型" min-width="90" show-overflow-tooltip />
        <el-table-column align="center" prop="customer_account" label="客户账号" min-width="120" show-overflow-tooltip />
        <el-table-column align="center" label="订单金额" width="110">
          <template #default="{ row }">{{ row.order_amount === null || row.order_amount === undefined ? '—' : money(row.order_amount) }}</template>
        </el-table-column>
        <el-table-column align="center" prop="problem_type" label="问题类型" min-width="100" show-overflow-tooltip />
        <el-table-column align="center" prop="description" label="问题描述" min-width="180" show-overflow-tooltip />
        <el-table-column align="center" prop="contact" label="投诉人联系方式" min-width="120" show-overflow-tooltip />
        <el-table-column align="center" prop="complaint_count" label="投诉次数" width="90" />
        <el-table-column align="center" label="是否升级投诉" width="110">
          <template #default="{ row }">{{ row.escalated || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="创建时间" width="150">
          <template #default="{ row }">{{ row.created_on ? datetime(row.created_on) : (row.created_raw || '—') }}</template>
        </el-table-column>
        <el-table-column align="center" label="最近处理时间" width="150">
          <template #default="{ row }">{{ row.handled_on ? datetime(row.handled_on) : '—' }}</template>
        </el-table-column>
        <el-table-column align="center" prop="channel" label="渠道来源" min-width="90" show-overflow-tooltip>
          <template #default="{ row }">{{ row.channel || '—' }}</template>
        </el-table-column>
        <el-table-column align="center" label="处理状态" width="100">
          <template #default="{ row }"><StatusPill :text="row.status || '未处理'" :tone="row.resolved ? 'up' : 'warn'" /></template>
        </el-table-column>
      </el-table>
      <div class="jc-row mt-16" style="justify-content: flex-end">
        <el-pagination background layout="total, prev, pager, next" :total="recordsTotal"
                       :page-size="20" :current-page="page" @current-change="loadRecords" />
      </div>
    </Panel>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'
import api from '@/api/client'
import { datetime, money, thousands } from '@/utils/format'
import PeriodFilter from './PeriodFilter.vue'

const route = useRoute()
const router = useRouter()

const loading = ref(false)
const recordsLoading = ref(false)
const summary = ref({})
const records = ref([])
const recordsTotal = ref(0)
const page = ref(1)
const period = ref({ year: dayjs().year(), month: dayjs().month() + 1 })
const pendingMode = ref(false)  // true：下方列表只显示待处理记录（卡片点击联动）

const kpi = computed(() => summary.value.kpi || {})
const year = computed(() => period.value.year)
const month = computed(() => period.value.month)
const pendingHint = computed(() =>
  pendingMode.value ? '再次点击返回全部记录' : '处理状态非「已解决」，点击查看明细')
const pendingTo = computed(() => {
  const query = { ...route.query }
  if (pendingMode.value) delete query.pending
  else query.pending = '1'
  return { path: route.path, query }
})

async function loadSummary() {
  loading.value = true
  try {
    summary.value = await api.get('/cs-workbench/xft/summary', { year: period.value.year, month: period.value.month })
  } finally {
    loading.value = false
  }
}

async function loadRecords(p = 1) {
  page.value = p
  recordsLoading.value = true
  try {
    const params = pendingMode.value
      ? { pending: true, page: p, page_size: 20 }
      : { year: period.value.year, month: period.value.month, page: p, page_size: 20 }
    const result = await api.get('/cs-workbench/xft/records', params)
    records.value = result.items
    recordsTotal.value = result.total
  } finally {
    recordsLoading.value = false
  }
}

function onPeriod({ year: y, month: m }) {
  period.value = { year: y, month: m }
  loadSummary()
  if (pendingMode.value) {
    // 切换统计时间时退出待处理联动，回到该月全部记录（URL 去掉 pending 触发重新加载）
    const query = { ...route.query }
    delete query.pending
    router.replace({ path: route.path, query })
  } else {
    loadRecords(1)
  }
}

// 卡片通过网址参数 pending=1 联动：进入/退出待处理模式时都重新加载列表
watch(() => route.query.pending, (value) => {
  pendingMode.value = value === '1'
  loadRecords(1)
}, { immediate: true })

onMounted(() => {
  loadSummary()
})
</script>

<!-- 原型视觉：仅作用于 .cs-proto 作用域，不影响其他页面与菜单 -->
<style src="./cs-proto.css"></style>

<style scoped>
.sync-error { font-size: 13px; color: #A23A2F; background: #FBEDEB; border: 1px solid #e2b8b3; border-radius: 6px; padding: 4px 10px; }
</style>
