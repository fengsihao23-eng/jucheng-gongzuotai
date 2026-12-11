<template>
  <section class="engineer-orders" aria-label="技术工程师任务统计" v-loading="loading">
    <TechnicalOrderSummary :cards="overview" label="月度任务概览" />

    <section class="jc-card engineer-roster" aria-labelledby="engineer-orders-title">
      <header class="engineer-header">
        <div class="engineer-heading">
          <h2 id="engineer-orders-title">技术工程师工作量</h2>
          <span v-if="report" class="roster-size"><el-icon aria-hidden="true"><User /></el-icon>{{ people.length }} 位工程师</span>
        </div>
        <div class="engineer-actions">
          <el-popover placement="bottom-end" :width="326" trigger="click">
            <template #reference><el-button link type="primary" :icon="InfoFilled">统计口径</el-button></template>
            <ul class="rules">
              <li>按任务负责人统计。运营任务按计划月份归月，重点和一般项目任务按计划完成日期归月。</li>
              <li>之前月份结转的任务一起统计。完成率为已完成任务数除以三类任务总数。</li>
            </ul>
          </el-popover>
          <el-button v-if="report?.can_manage_roster" type="primary" :icon="Plus" @click="openAdd">新增人员</el-button>
        </div>
      </header>

      <ul v-if="people.length" class="engineer-grid" aria-label="工程师任务">
        <li v-for="person in people" :key="person.user_id" class="engineer-card">
          <header class="person-header">
            <span class="person-avatar" aria-hidden="true">{{ person.name.slice(0, 1) }}</span>
            <h3>{{ person.name }}</h3>
            <span class="person-total"><strong class="jc-num">{{ person.total }}</strong> 项任务</span>
          </header>

          <div class="person-sources">
            <button v-for="source in sources" :key="source.key" type="button" :data-source="source.key"
                    :aria-label="`查看${person.name}${source.label} ${person[source.key]} 项任务`"
                    :aria-pressed="filter?.userId === person.user_id && filter?.source === source.id"
                    aria-controls="engineer-task-results" @click="inspect(person, source)">
              <span>{{ source.label }}</span>
              <strong class="jc-num">{{ person[source.key] }}</strong>
              <el-icon aria-hidden="true"><ArrowRight /></el-icon>
            </button>
          </div>

          <div class="person-completion">
            <span>已完成 <strong class="jc-num">{{ person.completed_count }}</strong></span>
            <span>完成率 <strong class="jc-num">{{ formatWorkOrderRate(person.completion_rate) }}</strong></span>
          </div>
          <div class="person-track" aria-hidden="true">
            <i :style="{ width: barWidth(person.completion_rate) }" />
          </div>
        </li>
      </ul>
      <el-empty v-else-if="report" description="人员名单为空" :image-size="64" />
    </section>

    <TechnicalEngineerTaskDetails id="engineer-task-results" :filter="filter" :month="report?.month" @clear="clearInspect" />

    <el-dialog v-model="adding" title="新增技术工程师" width="min(420px, calc(100vw - 24px))"
               append-to-body :close-on-click-modal="!saving" :close-on-press-escape="!saving" :show-close="!saving">
      <el-form label-position="top" @submit.prevent="save">
        <el-form-item label="在职员工">
          <el-select v-model="selectedId" filterable remote :remote-method="loadCandidates" :loading="finding"
                     :disabled="saving" placeholder="搜索员工姓名" aria-label="在职员工" class="candidate-select">
            <el-option v-for="person in candidates" :key="person.user_id" :value="person.user_id"
                       :label="[person.name, person.department].filter(Boolean).join(' · ')" />
          </el-select>
        </el-form-item>
      </el-form>
      <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon />
      <template #footer>
        <el-button :disabled="saving" @click="adding = false">取消</el-button>
        <el-button type="primary" :disabled="selectedId == null" :loading="saving" @click="save">添加</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, CircleCheck, Clock, InfoFilled, Plus, Stopwatch, Tickets, User } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import TechnicalEngineerTaskDetails from '@/components/TechnicalEngineerTaskDetails.vue'
import TechnicalOrderSummary from '@/components/TechnicalOrderSummary.vue'
import { formatWorkOrderRate } from '@/views/technicalOrderPerformance'

const props = defineProps({ report: Object, loading: Boolean })
const emit = defineEmits(['updated'])
const route = useRoute(), router = useRouter()
const sources = [
  { id: 'operations', key: 'operations_count', label: '运营项目', short: '运营' },
  { id: 'key', key: 'key_count', label: '重点项目', short: '重点' },
  { id: 'general', key: 'general_count', label: '一般项目', short: '一般' },
]
const people = computed(() => (props.report?.people || []).map(person => ({
  ...person,
  total: sources.reduce((count, source) => count + person[source.key], 0),
})))
const overview = computed(() => {
  const available = Boolean(props.report)
  const total = people.value.reduce((count, person) => count + person.total, 0)
  const completed = people.value.reduce((count, person) => count + person.completed_count, 0)
  const counts = sources.map(source => `${source.short} ${people.value.reduce((count, person) => count + person[source.key], 0)}`)
  return [
    { label: '月度任务', value: available ? total : '—', unit: '项', tone: 'orders-submitted', icon: Tickets,
      note: available ? counts.join(' · ') : '' },
    { label: '已完成', value: available ? completed : '—', unit: '项', tone: 'orders-completed', icon: CircleCheck },
    { label: '待完成', value: available ? total - completed : '—', unit: '项', tone: 'orders-pending', icon: Clock },
    { label: '完成率', value: formatWorkOrderRate(total ? completed / total : null), tone: 'orders-response', icon: Stopwatch,
      note: available && total ? `${completed} / ${total} 项已完成` : '' },
  ]
})
const filter = computed(() => {
  const person = people.value.find(row => String(row.user_id) === route.query.engineer)
  const source = sources.find(row => row.id === route.query.source)
  return person && source ? { userId: person.user_id, name: person.name, source: source.id, label: source.label } : null
})
const barWidth = rate => `${(rate ?? 0) * 100}%`
const adding = ref(false)
const saving = ref(false)
const finding = ref(false)
const candidates = ref([])
const selectedId = ref(null)
const formError = ref('')
let candidateRequest = 0

async function inspect(person, source) {
  await router.replace({ query: { ...route.query, view: 'engineers', month: props.report.month,
    engineer: String(person.user_id), source: source.id } })
  await nextTick()
  const detail = document.getElementById('engineer-task-results')
  detail?.querySelector('h2')?.focus({ preventScroll: true })
  detail?.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
}

function clearInspect() {
  router.replace({ query: { ...route.query, engineer: undefined, source: undefined } })
}

function openAdd() {
  selectedId.value = null
  formError.value = ''
  adding.value = true
  loadCandidates('')
}

async function loadCandidates(keyword) {
  const request = ++candidateRequest
  finding.value = true
  formError.value = ''
  try {
    const people = await api.get('/technical-orders/engineers/options', { keyword }, { silent: true })
    if (request === candidateRequest) candidates.value = people
  } catch (error) {
    if (request === candidateRequest) {
      candidates.value = []
      formError.value = error.message
    }
  } finally {
    if (request === candidateRequest) finding.value = false
  }
}

async function save() {
  if (selectedId.value == null || saving.value) return
  saving.value = true
  formError.value = ''
  try {
    const person = await api.post('/technical-orders/engineers', { user_id: selectedId.value }, { silent: true })
    adding.value = false
    ElMessage.success(`已添加 ${person.name}`)
    emit('updated')
  } catch (error) {
    formError.value = error.message
  } finally {
    saving.value = false
  }
}

onBeforeUnmount(() => { candidateRequest++ })
</script>

<style scoped>
.engineer-orders { display: grid; gap: 16px; min-width: 0; }
.engineer-roster { min-width: 0; }
.engineer-header, .engineer-heading, .engineer-actions { display: flex; align-items: center; flex-wrap: wrap; }
.engineer-header { justify-content: space-between; gap: 10px 16px; padding: 15px 18px 13px; }
.engineer-heading, .engineer-actions { gap: 8px 14px; }
.engineer-heading h2 { margin: 0; font-size: 17px; font-weight: 650; }
.roster-size { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--jc-ink-2); }
.roster-size :deep(.el-icon) { color: var(--jc-info); }
.engineer-actions :deep(.el-button + .el-button) { margin-left: 0; }

.engineer-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; list-style: none; margin: 0; padding: 0 18px 16px; }
.engineer-card { min-width: 0; padding: 13px; border: 1px solid var(--jc-line); border-radius: var(--jc-radius); }
.person-header { display: flex; align-items: center; gap: 9px; }
.person-avatar { display: grid; place-items: center; flex: 0 0 36px; height: 36px; border-radius: 9px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 15px; font-weight: 650; }
.person-header h3 { min-width: 0; margin: 0; font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.person-total { flex: 0 0 auto; margin-left: auto; color: var(--jc-ink-2); font-size: 11px; white-space: nowrap; }
.person-total strong { color: var(--jc-brand); font-size: 14px; }
.person-sources { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 13px 0; }
.person-sources button { display: grid; grid-template-columns: 1fr auto; gap: 2px; align-items: center; padding: 6px 7px; text-align: left;
  border: 1px solid transparent; border-radius: 6px; background: var(--source-light); color: var(--source-ink); cursor: pointer; font-size: 11px; }
.person-sources button span { grid-column: 1 / -1; }
.person-sources button strong { font-size: 19px; line-height: 1.17; font-weight: 650; }
.person-sources button:is(:hover, :focus-visible, [aria-pressed="true"]) { border-color: var(--source-ink); }
.person-sources button[aria-pressed="true"] strong { text-decoration: underline; text-underline-offset: 3px; }
[data-source="operations_count"] { --source-light: #edf2fb; --source-ink: #304d82; }
[data-source="key_count"] { --source-light: #f9f1e2; --source-ink: #785322; }
[data-source="general_count"] { --source-light: #eaf3f0; --source-ink: #38665e; }
.person-completion { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 4px 8px; color: var(--jc-ink-2); font-size: 11px; }
.person-completion strong { color: var(--jc-ink); margin-left: 2px; font-weight: 650; font-size: 12px; }
.person-track { margin-top: 6px; height: 5px; border-radius: 4px; overflow: hidden; background: var(--jc-up-bg); }
.person-track i { display: block; height: 100%; background: var(--jc-up); border-radius: inherit; }

.rules { margin: 0; padding-left: 18px; line-height: 1.6; }
.rules li + li { margin-top: 5px; }
.candidate-select { width: 100%; }
@media (max-width: 1270px) {
  .engineer-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}
@media (max-width: 1050px) {
  .engineer-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 660px) {
  .engineer-header { padding-inline: 12px; }
  .engineer-grid { grid-template-columns: minmax(0, 1fr); gap: 10px; padding-inline: 12px; }
}
</style>
