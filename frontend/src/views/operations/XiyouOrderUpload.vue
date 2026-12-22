<template>
  <el-button type="primary" plain @click="open = true">上传西柚订单</el-button>
  <el-dialog v-model="open" title="上传西柚订单" width="min(560px, 94vw)" append-to-body destroy-on-close
    :show-close="!saving" :close-on-click-modal="!saving" :close-on-press-escape="!saving" @close="reset">
    <div v-loading="loading || saving" class="order-upload">
      <p class="jc-muted jc-small">选择西柚后台导出的线上订单。按付款日期和学校汇总「已付款」订单，重复订单按编号更新。</p>
      <UploadBox ref="uploader" :disabled="saving || loading" accept=".xls,.xlsx" tip="支持 XLS / XLSX，单份 5 MB 以内，逐份确认" @change="preview" />
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
      <el-button v-if="error && file" class="retry-preview" @click="preview(file)">重新核对</el-button>
      <template v-if="review">
        <div class="order-review">
          <strong>{{ review.paid_count }} 笔已付款 · {{ money(review.paid_amount) }}</strong>
          <span v-if="review.first_date" class="jc-muted jc-small">{{ review.first_date }} 至 {{ review.last_date }}</span>
          <span v-if="review.excluded_count" class="jc-muted jc-small">{{ review.excluded_count }} 笔其他状态订单未计入收入</span>
        </div>
        <p v-if="hasChanges">新增 {{ review.added }} 笔 · 更新 {{ review.updated }} 笔 · 移出 {{ review.removed }} 笔 · 净变动 {{ money(review.net_amount) }}</p>
        <p v-else class="jc-muted">没有需要更新的订单。</p>
      </template>
    </div>
    <template #footer>
      <el-button :disabled="saving" @click="open = false">取消</el-button>
      <el-button v-if="uploader?.count > 1" :disabled="saving || loading" @click="uploader.advance()">跳过此份</el-button>
      <el-button type="primary" :disabled="!hasChanges || loading" :loading="saving" @click="confirm">确认导入</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { money } from '@/utils/format'

const props = defineProps({ projectId: Number })
const emit = defineEmits(['saved'])
const base = computed(() => '/operations/' + props.projectId + '/income/xiyou-orders/')
const open = ref(false), file = ref(null), review = ref(null), error = ref('')
const loading = ref(false), saving = ref(false)
const hasChanges = computed(() => Boolean(review.value && (review.value.added || review.value.updated || review.value.removed)))
const uploader = ref()
let request = 0
watch(() => props.projectId, () => { open.value = false; reset() })

function reset() {
  request += 1
  file.value = null
  review.value = null
  error.value = ''
  loading.value = false
}

async function preview(selected) {
  reset()
  if (!selected) return
  file.value = selected
  const id = request
  loading.value = true
  try {
    const result = await api.upload(base.value + 'preview', selected, {}, { silent: true })
    if (id === request) review.value = result
  } catch (err) {
    if (id === request) error.value = err.message
  } finally {
    if (id === request) loading.value = false
  }
}

async function confirm() {
  if (!hasChanges.value || saving.value || loading.value) return
  const id = request
  saving.value = true
  try {
    const result = await api.upload(base.value + 'confirm', file.value, {
      expected_preview: review.value.preview_token,
    }, { silent: true })
    if (id !== request) return
    ElMessage.success('西柚订单已更新')
    if (!uploader.value?.advance()) open.value = false
    emit('saved', result)
  } catch (err) {
    if (id !== request) return
    review.value = null
    error.value = err.message
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.order-upload, .order-review { display: grid; gap: 8px; }
.order-upload > p { margin: 0; }
.order-review { background: var(--jc-surface-2); border-radius: var(--jc-radius); padding: 12px; gap: 4px; }
.retry-preview { justify-self: start; }
</style>
