<template>
  <el-dialog v-model="visible" :title="initial ? '调整任务安排' : '安排任务'" width="min(700px, 94vw)" class="key-task-form" align-center append-to-body destroy-on-close
    :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving">
    <el-form ref="formRef" :model="form" label-position="top" scroll-to-error :disabled="saving">
      <KeyTaskFields :plan="form" :users="users" :completed="completed" :general="!project.is_key" />
      <el-form-item v-if="initial?.assignment_attachments?.length" label="任务附件">
        <FeedbackAttachmentList :files="initial.assignment_attachments" label="任务附件" />
      </el-form-item>
      <p class="jc-small jc-muted">任务安排后通知负责人。超过反馈截止时间仍未提交进展时，企业微信提醒负责人填写。</p>
    </el-form>
    <template #footer>
      <div class="jc-row wrap assignment-footer">
        <FeedbackAttachmentPicker v-model="attachments" input-label="选择任务附件" :disabled="saving" />
        <div class="jc-row">
          <el-button :disabled="saving" @click="visible = false">取消</el-button>
          <el-button type="primary" :loading="saving" @click="save">保存安排</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { submitWithAttachments } from '@/api/feedback'
import FeedbackAttachmentList from '@/components/records/FeedbackAttachmentList.vue'
import FeedbackAttachmentPicker from '@/components/records/FeedbackAttachmentPicker.vue'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'
import KeyTaskFields from './KeyTaskFields.vue'
import { taskDateError, taskPlan } from './keyTaskPlan'

const props = defineProps({ modelValue: Boolean, project: Object, initial: Object, tasksPath: String })
const emit = defineEmits(['update:modelValue', 'saved'])
const visible = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) })
const form = reactive({ nodes: [] }), formRef = ref(), saving = ref(false), users = ref([])
const attachments = ref([])
const completed = computed(() => new Set((props.initial?.nodes || []).filter(node => node.completed_on).map(node => node.id)))

watch(visible, async open => {
  attachments.value = []
  if (!open) return
  Object.assign(form, taskPlan(props.project, props.initial))
  try {
    const result = props.project.is_key
      ? await api.get('/market/key-options', { project_code: props.project.project_code })
      : await api.get(`${props.tasksPath}/options`)
    users.value = result.users
  }
  catch { /* 请求错误由接口提示统一显示。 */ }
}, { immediate: true })

async function save() {
  if (saving.value || !formRef.value) return
  saving.value = true
  try {
    if (!await formRef.value.validate().catch(() => false)) return
    const error = taskDateError(form, props.project)
    if (error) return ElMessage.warning(error)
    const result = props.initial
      ? await submitWithAttachments(`${props.tasksPath}/${props.initial.id}`, { ...form, expected_revision: props.initial.revision }, attachments.value, 'put')
      : await submitWithAttachments(props.tasksPath, form, attachments.value)
    visible.value = false
    ElMessage.success('任务安排已保存')
    announceBusinessChange()
    emit('saved', result)
  } catch { /* 提交失败时保留已填内容。 */ }
  finally { saving.value = false }
}
</script>

<style scoped>
:global(.key-task-form > .el-dialog__body) { max-height: min(70dvh, calc(100dvh - 160px)); overflow: auto; }
.assignment-footer { justify-content: flex-end; }
.assignment-footer > .jc-row { gap: 8px; }
.assignment-footer .el-button + .el-button { margin-left: 0; }
</style>
