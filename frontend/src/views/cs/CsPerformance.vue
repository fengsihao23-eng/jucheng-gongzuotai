<!-- C3 客服绩效：按「负责人」分组统计所选月份的客服坐席绩效汇总表（PRD 4.3）。
     已结束的月份显示当月结束时保存（固化）的结果，未结束的月份按最新同步数据实时计算，
     页面写法相同。分数 = 处理量得分（最高 60）+ 解决率得分（最高 50），最高 110 分。 -->
<template>
  <div class="jc-page cs-proto" v-loading="loading">
    <PageHeader title="客服绩效" desc="按负责人统计当月接待、解决情况与绩效分数；每月结束后结果保存固定，不再随在线表格后续修改变化。">
      <span v-if="result.settled" class="jc-muted jc-small">该月结果已保存固定</span>
    </PageHeader>

    <PeriodFilter :years="years" @change="onPeriod" />

    <Panel class="mt-16" title="客服坐席绩效汇总" :sub="`${year} 年 ${month} 月 · 默认按本月接待从多到少排列`">
      <el-table :data="result.rows" v-loading="loading">
        <el-table-column label="客服坐席" align="center">
          <template #default="{ row }">{{ row.agent }}</template>
        </el-table-column>
        <el-table-column label="本月接待" align="center">
          <template #default="{ row }"><span class="jc-num">{{ thousands(row.handled) }}</span></template>
        </el-table-column>
        <el-table-column label="已解决" align="center">
          <template #default="{ row }"><span class="jc-num">{{ thousands(row.resolved) }}</span></template>
        </el-table-column>
        <el-table-column label="解决率" align="center">
          <template #default="{ row }"><span class="jc-num">{{ percent(row.resolve_rate, 1) }}</span></template>
        </el-table-column>
        <el-table-column label="部门平均人均处理问题数" align="center">
          <template #default="{ row }"><span class="jc-num">{{ thousands(Math.round(result.dept_avg)) }}</span></template>
        </el-table-column>
        <el-table-column label="分数" align="center">
          <template #default="{ row }">
            <span class="jc-num" style="font-weight: 600">{{ row.score.toFixed(1) }}</span>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="result.rows && !result.rows.length" class="jc-muted" style="text-align: center; padding: 20px 0">
        暂无数据（所选月份没有咨询记录）
      </div>
      <div class="jc-muted jc-small caliber">
        口径：部门平均人均处理问题数 = 当月全部咨询条数 ÷ 当月有咨询记录的负责人人数（各行相同）；
        处理量得分 = min(本人接待 ÷ 部门人均, 1.2) × 100 × 50%（最高 60 分）；
        解决率得分 = 解决率 × 100 × 50%（最高 50 分）；分数 = 两项得分之和（最高 110 分）。
        负责人为空的咨询不归入任何坐席；上月遗留工单不计入本月解决率。
      </div>
    </Panel>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import dayjs from 'dayjs'
import api from '@/api/client'
import { percent, thousands } from '@/utils/format'
import PeriodFilter from './PeriodFilter.vue'

const loading = ref(false)
const result = ref({ rows: [] })
const period = ref({ year: dayjs().year(), month: dayjs().month() + 1 })

const year = computed(() => period.value.year)
const month = computed(() => period.value.month)
const years = computed(() => (result.value.years?.length ? result.value.years : [dayjs().year()]))

async function load() {
  loading.value = true
  try {
    result.value = await api.get('/cs-workbench/performance', { year: period.value.year, month: period.value.month })
  } finally {
    loading.value = false
  }
}

function onPeriod({ year: y, month: m }) {
  period.value = { year: y, month: m }
  load()
}

onMounted(load)
</script>

<style scoped>
.caliber { margin-top: 10px; line-height: 1.8; }
</style>

<!-- 原型视觉：仅作用于 .cs-proto 作用域，不影响其他页面与菜单 -->
<style src="./cs-proto.css"></style>
