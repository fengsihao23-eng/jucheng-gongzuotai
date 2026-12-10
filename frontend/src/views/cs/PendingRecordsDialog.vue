<!-- 待处理问题列表弹窗（R2）：点击「待处理问题数量」指标卡后下钻。
     列出所有进度情况不是「已解决」的咨询，按填写时间从新到旧，每页 20 条；
     列与「问题咨询详细记录」表相同，总条数由接口返回、与卡片数字一致。 -->
<template>
  <el-dialog :model-value="modelValue" title="待处理问题列表" width="960px" top="8vh"
             @update:model-value="$emit('update:modelValue', $event)" @closed="$emit('closed')">
    <el-table :data="items" v-loading="loading" size="default">
      <el-table-column prop="customer_name" label="客户昵称" min-width="110" show-overflow-tooltip />
      <el-table-column prop="source_text" label="咨询来源" min-width="150" show-overflow-tooltip />
      <el-table-column label="所属项目" min-width="100" show-overflow-tooltip>
        <template #default="{ row }">{{ row.project_name || '—' }}</template>
      </el-table-column>
      <el-table-column prop="problem_type" label="问题类型" min-width="100" show-overflow-tooltip />
      <el-table-column label="填写时间" width="110">
        <template #default="{ row }">{{ row.filled_at ? date(row.filled_at) : row.filled_raw }}</template>
      </el-table-column>
      <el-table-column prop="description" label="问题描述" min-width="180" show-overflow-tooltip />
      <el-table-column prop="owner_name" label="负责人" width="90" />
      <el-table-column label="进度情况" width="100">
        <template #default="{ row }"><StatusPill :text="row.progress || '未处理'" :tone="pillTone(row.progress)" /></template>
      </el-table-column>
    </el-table>
    <div class="jc-row between mt-16">
      <span class="jc-muted jc-small">共 {{ total }} 条待处理咨询（与「待处理问题数量」一致）</span>
      <el-pagination background layout="prev, pager, next" :total="total" :page-size="20"
                     :current-page="page" @current-change="load" />
    </div>
  </el-dialog>
</template>

<script setup>
import { ref, watch } from 'vue'
import api from '@/api/client'
import { date } from '@/utils/format'

const props = defineProps({ modelValue: Boolean })
const emit = defineEmits(['update:modelValue', 'closed'])

const items = ref([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)

const pillTone = (progress) => (progress === '已解决' ? 'up' : progress === '处理中' ? 'warn' : '')

async function load(p = 1) {
  page.value = p
  loading.value = true
  try {
    const result = await api.get('/cs-workbench/consult/pending', { page: p, page_size: 20 })
    items.value = result.items
    total.value = result.total
  } finally {
    loading.value = false
  }
}

watch(() => props.modelValue, (open) => open && load(1))
</script>
