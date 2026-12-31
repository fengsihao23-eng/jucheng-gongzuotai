<template>
  <div v-if="row.workflow" class="workflow">
    <div class="workflow-cell" role="group" :aria-label="row.school_name + '处理状态'">
      <div v-for="pair in pairs" :key="pair.field" class="workflow-pair">
        <el-checkbox v-for="option in pair.options" :key="option.status"
                     :model-value="row.workflow[pair.field] === option.value"
                     :disabled="busy || !row.workflow.can_change || (option.status === 'unclaimed' && !row.workflow.can_withdraw)"
                     @change="choose(pair, option)">{{ option.label }}</el-checkbox>
      </div>
    </div>
    <div v-if="row.recovered_at" class="history-actions">
      <el-button link type="primary" @click="$emit('process', row)">处理记录</el-button>
      <el-button v-if="row.workflow.can_undo" link type="warning" :disabled="busy"
                 @click="$emit('undo', row)">撤回恢复</el-button>
    </div>
  </div>
  <span v-else class="no-workflow">—</span>
</template>

<script setup>
const props = defineProps({ row: { type: Object, required: true }, pairs: { type: Array, required: true }, busy: Boolean })
const emit = defineEmits(['choose', 'process', 'undo'])
function choose(pair, option) {
  const { row, busy } = props
  if (!busy && row.workflow.can_change && (['ordered', 'claimed'].includes(option.status) || row.workflow[pair.field] !== option.value)) {
    emit('choose', row, option.status)
  }
}
</script>

<style scoped>
.workflow { container-type: inline-size; }
.workflow-cell { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0 10px; }
.workflow-pair { display: inline-flex; gap: 8px; white-space: nowrap; }
.workflow-pair :deep(.el-checkbox) { margin: 0; height: 26px; }
.workflow-pair :deep(.el-checkbox__label) { padding-inline-start: 4px; font-size: 12px; }
.workflow-pair :deep(.el-checkbox.is-checked.is-disabled .el-checkbox__label) { color: #415270; font-weight: 600; }
.workflow-pair :deep(.el-checkbox.is-disabled.is-checked .el-checkbox__inner) { background: #7888a5; border-color: #7888a5; }
.workflow-pair :deep(.el-checkbox.is-disabled.is-checked .el-checkbox__inner::after) { border-color: #fff; }
.no-workflow { color: var(--jc-ink-3); }
.history-actions { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin-top: 4px; }
.history-actions :deep(.el-button) { font-size: 12px; margin-left: 0; }
@container (max-width: 378px) {
  .workflow-cell { flex-direction: column; align-items: center; }
  .workflow-pair { gap: 12px; }
}
</style>
