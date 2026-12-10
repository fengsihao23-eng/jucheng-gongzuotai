<!-- 统计时间筛选条：C1/C2/C3 三个页面共用（PRD 3.3）。
     年份下拉（选项来自接口返回的有记录年份）、月份下拉、「本月」按钮、「查询」按钮、
     右侧「当前：YYYY 年 M 月」文字。按项目统一规定，选择不立即触发查询，点「查询」才通知页面刷新。 -->
<template>
  <div class="period jc-row between">
    <div class="jc-row" style="gap: 10px">
      <span class="jc-muted">统计时间</span>
      <el-select v-model="yearSel" style="width: 116px" size="default">
        <el-option v-for="y in years" :key="y" :label="y + ' 年'" :value="y" />
      </el-select>
      <el-select v-model="monthSel" style="width: 92px">
        <el-option v-for="m in 12" :key="m" :label="m + ' 月'" :value="m" />
      </el-select>
      <el-button type="primary" plain @click="submit">查询</el-button>
      <el-button text @click="reset">本月</el-button>
    </div>
    <span class="jc-muted jc-small">当前：{{ yearSel }} 年 {{ monthSel }} 月</span>
  </div>
</template>

<script setup>
import { ref, watch } from 'vue'
import dayjs from 'dayjs'

const props = defineProps({ years: { type: Array, default: () => [] } })
const emit = defineEmits(['change'])

const now = () => ({ y: dayjs().year(), m: dayjs().month() + 1 })
const yearSel = ref(now().y)
const monthSel = ref(now().m)

// 接口返回可选年份后，保证当前选中的年份在选项里（一定包含当前年份）
watch(() => props.years, (years) => {
  if (years?.length && !years.includes(yearSel.value)) yearSel.value = years[0]
}, { immediate: true })

function submit() {
  emit('change', { year: yearSel.value, month: monthSel.value })
}

function reset() {
  const { y, m } = now()
  yearSel.value = y
  monthSel.value = m
  emit('change', { year: y, month: m })
}

defineExpose({ submit })
</script>

<style scoped>
.period { margin-bottom: 14px; align-items: center; }
</style>
