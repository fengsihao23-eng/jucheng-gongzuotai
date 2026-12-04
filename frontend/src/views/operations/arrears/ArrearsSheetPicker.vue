<template>
  <div>
    <div class="jc-ar-head">
      <div>
        <div class="jc-ar-crumb">运营项目 › 项目总览 › 一键报警 › 欠款维护 › 催收进度 › {{ state.sheets.taskTitle || '选择数据表' }}</div>
        <h1 class="jc-ar-title">{{ state.sheets.taskTitle || '选择数据表' }}</h1>
      </div>
    </div>

    <ArrearsActions page="G" :op="op" :task-id="taskId" />

    <div v-loading="state.sheets.loading">
      <div v-if="state.sheets.items.length" class="jc-ar-sheet-grid">
        <div v-for="sheet in state.sheets.items" :key="sheet.index" class="jc-ar-sheet-card"
             role="button" tabindex="0" :aria-label="sheet.name" @click="openSheet(sheet)"
             @keyup.enter="openSheet(sheet)">
          <span class="jc-ar-sheet-name">{{ sheet.name }}</span>
        </div>
      </div>
      <el-empty v-else-if="!state.sheets.loading"
                :description="`当前文件没有以「${prefixOf(op)}」开头的 sheet，请按命名规范补充。`" :image-size="80" />
    </div>
  </div>
</template>

<script setup>
import { inject } from 'vue'
import { prefixOf } from './useArrears'
import ArrearsActions from './ArrearsActions.vue'

const props = defineProps({
  op: { type: String, default: 'telecom' },
  taskId: { type: [Number, String], default: null },
})
const emit = defineEmits(['navigate'])
const ctx = inject('arrearsWorkspace')
const { state } = ctx

function openSheet(sheet) {
  // index 是 sheets 列表的原始 0-based 下标（不是筛选后下标）。
  emit('navigate', { page: 'F', op: props.op, taskId: props.taskId, sheetIndex: sheet.index })
}
</script>
