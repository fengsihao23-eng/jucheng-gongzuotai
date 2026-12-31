<template>
  <div class="history-tools">
    <el-radio-group v-model="view" aria-label="历史项目分类">
      <el-radio-button value="archived">已归档项目 · {{ archived.length }}</el-radio-button>
      <el-radio-button value="sources">原始项目报表</el-radio-button>
      <el-radio-button v-if="canManage" value="removed">已删除 · {{ removed.length }}</el-radio-button>
    </el-radio-group>
    <el-input v-if="view !== 'sources'" v-model="query" clearable placeholder="搜索项目名称或编号" aria-label="搜索历史项目" />
  </div>
  <ProjectReportSources v-if="view === 'sources'" bare />
  <template v-else>
    <p class="hint">下表保留{{ archivedView ? '归档' : '删除' }}时的金额。{{ archivedView ? '点击项目可核对原统计周的业务明细。' : '恢复后将重新计入当前项目利润表。' }}</p>
    <el-table :data="filtered" row-key="project_code" empty-text="没有匹配的历史项目" @row-click="row => archivedView && emit('detail', row)">
      <el-table-column label="项目" min-width="245" fixed>
        <template #default="{ row }">
          <b>{{ row.name }}</b>
          <div class="jc-muted jc-small">{{ row.project_code }} · {{ BUSINESS_LINES[row.business_line] || row.business_line }}</div>
        </template>
      </el-table-column>
      <el-table-column prop="archive_week" label="统计周" width="108" />
      <el-table-column v-for="(label,key) in columns" :key="key" :label="label" min-width="122" align="right">
        <template #default="{ row }">{{ money(row[key]) }}</template>
      </el-table-column>
      <el-table-column label="毛利率" width="90" align="right">
        <template #default="{ row }">{{ percent(row.gross_margin) }}</template>
      </el-table-column>
      <el-table-column :label="archivedView ? '归档时间' : '删除时间'" width="147">
        <template #default="{ row }">{{ datetime(row.position_at) }}</template>
      </el-table-column>
      <el-table-column v-if="canManage || (archivedView && canReport)" label="操作" :width="archivedView && canManage ? 165 : 95" fixed="right">
        <template #default="{ row }">
          <el-button v-if="archivedView && canReport" link type="primary" @click.stop="emit('operating', row)">经营报表</el-button>
          <el-button v-if="canManage" link type="primary" @click.stop="emit('restore', row)">恢复</el-button>
        </template>
      </el-table-column>
    </el-table>
  </template>
</template>
<script setup>
import { computed, ref } from 'vue'
import { useAuth } from '@/store/auth'
import { BUSINESS_LINES, datetime, money, percent } from '@/utils/format'
import ProjectReportSources from '@/components/ProjectReportSources.vue'
const props = defineProps({ archived: Array, removed: Array, canManage: Boolean })
const auth = useAuth()
const canReport = computed(() => auth.hasSection('profit', 'operating'))
const emit = defineEmits(['detail', 'operating', 'restore'])
const columns = { income: '累计收入', cost: '累计成本', cost_payable: '含待支付', gross_profit: '毛利' }
const view = ref(props.archived.length ? 'archived' : 'sources'), query = ref('')
const archivedView = computed(() => view.value === 'archived')
const filtered = computed(() => {
  const key = query.value.trim().toLowerCase()
  return (archivedView.value ? props.archived : props.removed).filter(row =>
    [row.name, row.project_code, ...(row.group_codes || [])].some(value => value.toLowerCase().includes(key)))
})
</script>
<style scoped>
.history-tools { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; padding: 14px 18px; }
.history-tools .el-input { max-width: 242px; }
.hint { color: var(--jc-ink-3); margin: 0 18px 12px; font-size: 12px; }
@media (max-width: 560px) {
  .history-tools { padding: 10px; }
  .history-tools :deep(.el-radio-button__inner) { padding: 8px 5px; font-size: 12px; }
}
</style>
