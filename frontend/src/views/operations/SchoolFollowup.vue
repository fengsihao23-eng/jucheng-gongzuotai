<template>
  <section v-if="!direct" class="school-followup" aria-label="跟进反馈">
    <div class="jc-row between">
      <h4>跟进反馈</h4>
      <el-button v-if="project.can_record_visits" type="primary" @click="start">填写跟进反馈</el-button>
    </div>
    <el-timeline v-if="items.length" class="visit-timeline">
      <el-timeline-item v-for="visit in items" :key="visit.id" v-record-delete="visitRemoval(visit)"
        :timestamp="`${visit.occurred_on} · ${visit.author}`" placement="top">
        <StatusPill v-if="visit.status" :text="TASK_STATUS[visit.status]" :tone="tone(visit.status)" />
        <p class="plain">{{ visit.content }}</p>
        <p v-if="visit.incomplete_reason" class="plain"><b>未完成原因</b> {{ visit.incomplete_reason }}</p>
        <p v-if="visit.next_action" class="plain"><b>下一步</b> {{ visit.next_action }}</p>
        <p v-if="visit.next_contact_date" class="jc-small jc-muted">下次跟进 {{ visit.next_contact_date }}</p>
        <FeedbackAttachmentList :files="visit.attachments" />
        <small class="jc-muted">录入时间 {{ datetime(visit.created_at) }}</small>
      </el-timeline-item>
    </el-timeline>
    <p v-else class="jc-small jc-muted">暂无跟进反馈。</p>
  </section>
  <el-dialog v-if="direct || project.can_record_visits" v-model="open" :title="direct ? '任务详情' : '跟进反馈'" class="ops-task-dialog"
    :width="direct ? 'min(1050px, calc(100vw - 40px))' : 'min(680px, calc(100vw - 40px))'" align-center append-to-body destroy-on-close
    :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving"
    @closed="finishDialog">
    <div class="visit-form">
      <template v-if="direct">
        <header class="outreach-identity">
          <div>
            <div class="jc-row wrap"><StatusPill :text="STAGES[school.stage]" tone="brand" dot /><small class="jc-muted">市场开拓</small></div>
            <h2>{{ school.name }}</h2>
            <p class="jc-muted">{{ project.name }} · {{ school.region || '区域待定' }}</p>
          </div>
          <div class="outreach-actions">
            <el-button v-if="canAssign" plain :disabled="saving" @click="assignAfterClose = true; open = false">安排开拓任务</el-button>
            <el-button plain :disabled="saving" @click="showDetails = true; open = false">过程记录</el-button>
          </div>
        </header>
        <dl class="outreach-facts">
          <div><dt>负责人</dt><dd>{{ owners || '待安排' }}</dd></div>
          <div><dt>下次跟进</dt><dd>{{ school.next_contact_date || '待安排' }}</dd></div>
          <div><dt>客户意向</dt><dd>{{ POTENTIAL[school.potential] || '待确认' }}</dd></div>
          <div><dt>跟进进度</dt><dd>{{ school.latest_visit ? '已反馈' : '待反馈' }}</dd></div>
        </dl>
        <el-alert v-if="overdue" title="已过计划跟进日期，请反馈进展和下一步安排。" type="warning" :closable="false" class="mb-16" />
      </template>
      <div v-else class="visit-heading"><h3>{{ school.name }}</h3></div>

      <div :class="{ 'outreach-columns': direct && project.can_record_visits }">
        <div v-if="direct" class="outreach-details">
          <section class="outreach-section">
            <h3>跟进要求</h3><p class="plain">{{ school.next_action || '待补充下一步安排' }}</p>
          </section>
          <section class="outreach-section">
            <h3>最近跟进</h3>
            <template v-if="school.latest_visit">
              <small class="jc-muted">{{ school.latest_visit.occurred_on }} · {{ school.latest_visit.author }}</small>
              <p class="plain">{{ school.latest_visit.content }}</p>
              <p v-if="school.latest_visit.incomplete_reason" class="plain jc-muted">{{ school.latest_visit.incomplete_reason }}</p>
            </template>
            <p v-else class="jc-muted">尚未登记实际跟进。</p>
          </section>
          <section v-if="tasks.length" class="outreach-section">
            <h3>关联开拓任务</h3>
            <button v-for="task in tasks" :key="task.id" type="button" class="related-task"
                    :disabled="saving" @click="linkedTask = task; open = false">
              <span>{{ task.title }}</span><small>{{ task.owner_name }} · {{ TASK_STATUS[task.status] }}</small>
            </button>
          </section>
        </div>
        <section v-if="project.can_record_visits" :class="{ 'outreach-section outreach-feedback': direct }">
          <h3 v-if="direct">任务反馈</h3>
          <TaskFeedbackForm ref="formRef" v-model:drafting="drafting" :form="form" :saving="saving"
            :draft-endpoint="endpoint + '/draft'">
            <template #before>
              <el-form-item label="实际跟进日期" prop="occurred_on" :rules="[{ required: true, message: '选择实际跟进日期' }]">
                <el-date-picker v-model="form.occurred_on" type="date" value-format="YYYY-MM-DD" aria-label="实际跟进日期" />
              </el-form-item>
            </template>
            <el-form-item label="下次跟进日期（可选）">
              <el-date-picker v-model="form.next_contact_date" type="date" value-format="YYYY-MM-DD" aria-label="下次跟进日期" />
            </el-form-item>
            <el-form-item v-if="canTransition && form.status === 'done'" label="转入目标客户（可选）">
              <el-select v-model="form.target_stage" aria-label="转入目标客户" placeholder="保持当前阶段" clearable>
                <el-option label="已签约" value="won" />
                <el-option label="运营中" value="operating" />
              </el-select>
            </el-form-item>
          </TaskFeedbackForm>
        </section>
      </div>
    </div>
    <template #footer>
      <div class="visit-actions">
        <FeedbackAttachmentPicker v-if="project.can_record_visits" v-model="attachments" :disabled="saving" />
        <el-button :disabled="saving" @click="open = false">关闭</el-button>
        <el-button v-if="project.can_record_visits" type="primary" :loading="saving" :disabled="drafting" @click="save">提交进展</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { submitFeedback } from '@/api/feedback'
import FeedbackAttachmentList from '@/components/records/FeedbackAttachmentList.vue'
import FeedbackAttachmentPicker from '@/components/records/FeedbackAttachmentPicker.vue'
import { useAuth } from '@/store/auth'
import { recordRemoval } from '@/composables/useRecordDeletion'
import { datetime } from '@/utils/format'
import TaskFeedbackForm from './TaskFeedbackForm.vue'
import { POTENTIAL, STAGES, TASK_STATUS, announceChange, tone } from './shared'

const props = defineProps({ project: Object, school: Object, tasks: { type: Array, default: () => [] }, direct: Boolean })
const emit = defineEmits(['saved', 'closed', 'assign', 'open-task'])
const auth = useAuth()
const items = ref([]), open = ref(false), saving = ref(false), drafting = ref(false), formRef = ref()
const form = reactive({}), stageAtOpen = ref(null)
const showDetails = ref(false)
const assignAfterClose = ref(false), linkedTask = ref(null)
const owners = computed(() => [...new Set(props.tasks.map(task => task.owner_name).filter(Boolean))].join('、'))
const overdue = computed(() => props.school.next_contact_date && props.school.next_contact_date < props.project.today
  && !['won', 'operating', 'lost'].includes(props.school.stage))
const canAssign = computed(() => props.project.can_manage && props.project.status === 'active'
  && props.project.visible_sections.includes('tasks'))

function finishDialog() {
  if (assignAfterClose.value) emit('assign')
  if (linkedTask.value) emit('open-task', linkedTask.value)
  emit('closed', showDetails.value)
}
const attachments = ref([])
const endpoint = computed(() => `/operations/${props.project.id}/schools/${props.school.id}/visits`)
const canTransition = computed(() => props.project.can_manage && !['won', 'operating'].includes(stageAtOpen.value))
let request = 0, submission
watch(attachments, () => { submission = null })

const visitRemoval = row => (props.project.can_manage || auth.hasDeleteGrant) &&
  recordRemoval('operation-visit', row.id, row.occurred_on, async () => { await load(); emit('saved') },
    { title: '删除学校跟进记录' })

function start() {
  Object.assign(form, {
    occurred_on: props.project.today, status: 'doing', content: '', next_step: '', incomplete_reason: '',
    next_contact_date: null, target_stage: null,
  })
  stageAtOpen.value = props.school.stage
  showDetails.value = false
  assignAfterClose.value = false
  linkedTask.value = null
  attachments.value = []
  submission = null
  open.value = true
}

async function load() {
  const version = ++request
  try {
    const { items: rows } = await api.get(endpoint.value)
    if (version === request) items.value = rows
  } catch { /* API client displays the read error. */ }
}
watch(endpoint, () => {
  if (props.direct) {
    start()
  } else {
    open.value = false
    items.value = []
    load()
  }
}, { immediate: true })

async function save() {
  if (saving.value || drafting.value || !formRef.value) return
  saving.value = true
  const url = endpoint.value
  try {
    if (!await formRef.value.validate().catch(() => false)) return
    if (form.status === 'blocked' && !form.incomplete_reason.trim()) return ElMessage.warning('请填写未完成原因')
    const transition = canTransition.value && form.status === 'done' && form.target_stage
      ? { stage: form.target_stage, expected_stage: stageAtOpen.value } : null
    const payload = {
      occurred_on: form.occurred_on, status: form.status, content: form.content,
      incomplete_reason: form.status === 'done' ? '' : form.incomplete_reason,
      next_action: form.next_step, next_contact_date: form.next_contact_date, transition,
    }
    const key = JSON.stringify(payload)
    if (submission?.key !== key) submission = { key, id: crypto.randomUUID() }
    await submitFeedback(url, { ...payload, client_id: submission.id }, attachments.value)
    announceChange()
    if (url !== endpoint.value) return
    attachments.value = []
    open.value = false
    if (!props.direct) await load()
    emit('saved')
    ElMessage.success(transition ? '进展已反馈，已转入目标客户' : '进展已反馈')
  } catch { /* Keep the draft for correction or retry. */ }
  finally { saving.value = false }
}
</script>

<style scoped>
.school-followup .between { flex-wrap: wrap; gap: 8px; margin: 12px 0; }
.school-followup h4 { margin: 0; }
.visit-form { padding: 16px clamp(14px, 4vw, 23px) 22px; }
.visit-heading { margin: 0 0 12px; }
.visit-heading h3 { margin: 0; font: 600 22px/1.4 var(--jc-font-serif); overflow-wrap: anywhere; }
.visit-form :deep(.el-select) { width: 100%; }
.visit-timeline { padding: 4px 0 0; }
.visit-timeline p { margin: 6px 0; }
.visit-actions { display: flex; justify-content: flex-end; align-items: center; flex-wrap: wrap; gap: 8px; }
.visit-actions .el-button + .el-button { margin-left: 0; }
.plain { white-space: pre-wrap; overflow-wrap: anywhere; }
.outreach-identity, .outreach-actions { display: flex; flex-wrap: wrap; gap: 8px 12px; }
.outreach-identity { justify-content: space-between; align-items: flex-start; }
.outreach-identity h2 { font: 600 clamp(21px, 3vw, 28px)/1.35 var(--jc-font-serif); margin: 8px 0 4px; overflow-wrap: anywhere; }
.outreach-identity p { margin: 0; font-size: 13px; }
.outreach-actions .el-button + .el-button { margin: 0; }
.outreach-facts { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 17px 0; }
.outreach-facts > div { min-width: 0; padding: 10px 12px; background: var(--jc-surface-2); border: 1px solid var(--jc-line); border-radius: 7px; }
.outreach-facts dt { font-size: 12px; color: var(--jc-ink-3); }.outreach-facts dd { margin: 5px 0 0; font-weight: 650; overflow-wrap: anywhere; }
.outreach-columns { display: grid; grid-template-columns: minmax(0, .95fr) minmax(0, 1fr); gap: 20px; align-items: start; }
.outreach-details { display: grid; gap: 10px; }.outreach-section { min-width: 0; border: 1px solid var(--jc-line); border-radius: 8px; padding: 14px; }
.outreach-section h3 { margin: 0 0 9px; font-size: 15px; }.outreach-section p { margin: 4px 0 0; line-height: 1.7; }
.related-task { display: grid; gap: 4px; width: 100%; margin-top: 6px; padding: 9px; text-align: left; font: inherit; color: var(--jc-brand); background: var(--jc-brand-50); border: 0; border-radius: 5px; cursor: pointer; overflow-wrap: anywhere; }
.related-task small { color: var(--jc-ink-3); }
@media (max-width: 720px) { .outreach-columns { grid-template-columns: minmax(0, 1fr); gap: 12px; }.outreach-feedback { grid-row: 1; }.outreach-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
