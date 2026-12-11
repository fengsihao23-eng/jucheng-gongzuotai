<template>
  <section class="engineer-orders" aria-labelledby="engineer-orders-title" v-loading="loading">
    <header class="engineer-header">
      <div class="engineer-heading">
        <h2 id="engineer-orders-title">月度任务总览</h2>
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

    <template v-if="people.length">
      <div class="engineer-summary">
        <section class="workload-panel" aria-labelledby="workload-title">
          <h3 id="workload-title">月度任务</h3>
          <div class="workload-count"><strong class="jc-num">{{ summary.total }}</strong><span>项</span></div>
          <div class="source-track" aria-hidden="true">
            <span v-for="source in summary.sources" :key="source.key" :data-source="source.key"
                  :style="{ flexGrow: source.count }" />
          </div>
          <dl class="source-legend">
            <div v-for="source in summary.sources" :key="source.key" :data-source="source.key">
              <dt><i aria-hidden="true" />{{ source.label }}</dt>
              <dd class="jc-num">{{ source.count }}</dd>
            </div>
          </dl>
        </section>

        <section class="jc-card completion-panel" aria-labelledby="completion-title">
          <div class="completion-copy">
            <h3 id="completion-title">整体完成进度</h3>
            <dl class="completion-counts">
              <div><dt>已完成</dt><dd class="jc-num">{{ summary.completed }} <small>项</small></dd></div>
              <div><dt>待完成</dt><dd class="jc-num">{{ summary.total - summary.completed }} <small>项</small></dd></div>
            </dl>
          </div>
          <div class="completion-ring" :style="{ '--completion': barWidth(summary.rate) }">
            <div class="ring-label">
              <strong class="jc-num">{{ formatWorkOrderRate(summary.rate) }}</strong>
              <span>完成率</span>
            </div>
          </div>
        </section>
      </div>

      <ul class="engineer-grid" aria-label="工程师任务">
        <li v-for="person in people" :key="person.user_id" class="jc-card engineer-card" :class="{ assigned: person.total > 0 }">
          <header class="person-header">
            <span class="person-avatar" aria-hidden="true">{{ person.name.slice(0, 1) }}</span>
            <h3>{{ person.name }}</h3>
            <span class="person-total"><strong class="jc-num">{{ person.total }}</strong> 项任务</span>
          </header>

          <dl class="person-sources">
            <div v-for="source in sources" :key="source.key" :data-source="source.key">
              <dt>{{ source.label }}</dt>
              <dd class="jc-num" :class="{ zero: !person[source.key] }">{{ person[source.key] }}</dd>
            </div>
          </dl>

          <div class="person-completion">
            <span>已完成 <strong class="jc-num">{{ person.completed_count }}</strong></span>
            <span>完成率 <strong class="jc-num">{{ formatWorkOrderRate(person.completion_rate) }}</strong></span>
          </div>
          <div class="person-track" aria-hidden="true">
            <i :style="{ width: barWidth(person.completion_rate) }" />
          </div>
        </li>
      </ul>
    </template>
    <el-empty v-else-if="report" class="jc-card" description="人员名单为空" :image-size="64" />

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
import { computed, onBeforeUnmount, ref } from 'vue'
import { InfoFilled, Plus, User } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { formatWorkOrderRate } from '@/views/technicalOrderPerformance'

const props = defineProps({ report: Object, loading: Boolean })
const emit = defineEmits(['updated'])
const sources = [
  { key: 'operations_count', label: '运营项目' },
  { key: 'key_count', label: '重点项目' },
  { key: 'general_count', label: '一般项目' },
]
const people = computed(() => (props.report?.people || []).map(person => ({
  ...person,
  total: sources.reduce((count, source) => count + person[source.key], 0),
})))
const summary = computed(() => {
  const total = people.value.reduce((count, person) => count + person.total, 0)
  const completed = people.value.reduce((count, person) => count + person.completed_count, 0)
  return {
    total, completed, rate: total ? completed / total : null,
    sources: sources.map(source => ({ ...source, count: people.value.reduce((count, person) => count + person[source.key], 0) })),
  }
})
const barWidth = rate => `${(rate ?? 0) * 100}%`
const adding = ref(false)
const saving = ref(false)
const finding = ref(false)
const candidates = ref([])
const selectedId = ref(null)
const formError = ref('')
let candidateRequest = 0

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
.engineer-orders { min-width: 0; min-height: 156px; }
.engineer-header, .engineer-heading, .engineer-actions { display: flex; align-items: center; flex-wrap: wrap; }
.engineer-header { justify-content: space-between; gap: 10px 16px; margin-bottom: 13px; }
.engineer-heading, .engineer-actions { gap: 8px 14px; }
.engineer-heading h2 { margin: 0; font-size: 18px; font-weight: 650; }
.roster-size { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--jc-ink-2); }
.roster-size :deep(.el-icon) { color: var(--jc-info); }
.engineer-actions :deep(.el-button + .el-button) { margin-left: 0; }

.engineer-summary { display: grid; grid-template-columns: minmax(0, 1.45fr) minmax(0, 1fr); gap: 14px; margin-bottom: 16px; }
.workload-panel, .completion-panel { min-width: 0; border-radius: var(--jc-radius); padding: 18px 22px; }
.workload-panel { color: #fff; background: #1d316a; box-shadow: var(--jc-shadow); }
.workload-panel h3, .completion-panel h3 { margin: 0; font-size: 14px; font-weight: 600; }
.workload-panel h3 { color: #ebf0fd; }
.workload-count { display: flex; align-items: baseline; gap: 8px; margin: 4px 0 13px; color: #dbe5ff; font-size: 14px; }
.workload-count strong { font-size: 42px; line-height: 1.1; color: #fff; font-weight: 680; }
.source-track { display: flex; height: 8px; border-radius: 5px; overflow: hidden; background: #435683; }
.source-track span { flex-basis: 0; background: var(--source-accent); }
.source-legend, .completion-counts, .person-sources { margin: 0; }
.source-legend { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 12px; margin-top: 12px; }
.source-legend > div { display: flex; align-items: center; gap: 6px 12px; flex-wrap: wrap; }
.source-legend dt { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: #e1e9ff; white-space: nowrap; }
.source-legend dt i { width: 7px; height: 7px; border-radius: 50%; background: var(--source-accent); }
.source-legend dd { margin: 0; font-size: 14px; font-weight: 650; }
[data-source="operations_count"] { --source-accent: #819fe5; --source-light: #edf2fb; --source-ink: #304d82; }
[data-source="key_count"] { --source-accent: #e3b36e; --source-light: #f9f1e2; --source-ink: #785322; }
[data-source="general_count"] { --source-accent: #8ac4b5; --source-light: #eaf3f0; --source-ink: #38665e; }

.completion-panel { display: flex; align-items: center; justify-content: space-between; gap: 12px 20px; }
.completion-counts { display: flex; flex-wrap: wrap; gap: 12px 24px; margin-top: 16px; }
.completion-counts dt { margin-bottom: 3px; color: var(--jc-ink-2); font-size: 12px; }
.completion-counts dd { margin: 0; font-size: 24px; font-weight: 660; line-height: 1.15; }
.completion-counts div:first-child dd { color: var(--jc-up); }
.completion-counts small { font-size: 11px; font-weight: 400; color: var(--jc-ink-2); }
.completion-ring { display: grid; place-items: center; flex: 0 0 auto; width: 106px; height: 106px; border-radius: 50%; background: conic-gradient(var(--jc-up) var(--completion), #e9eee9 0); }
.ring-label { display: grid; place-content: center; justify-items: center; gap: 2px; width: 88px; height: 88px; border-radius: 50%; background: var(--jc-surface); }
.ring-label strong { color: var(--jc-up); font-weight: 680; font-size: 23px; line-height: 1.15; }
.ring-label span { color: var(--jc-ink-2); font-size: 11px; }

.engineer-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; list-style: none; margin: 0; padding: 0; }
.engineer-card { min-width: 0; padding: 15px; }
.engineer-card.assigned { border-color: #ced8eb; }
.person-header { display: flex; align-items: center; gap: 9px; }
.person-avatar { display: grid; place-items: center; flex: 0 0 36px; height: 36px; border-radius: 9px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 15px; font-weight: 650; }
.person-header h3 { min-width: 0; margin: 0; font-size: 15px; font-weight: 650; overflow-wrap: anywhere; }
.person-total { flex: 0 0 auto; margin-left: auto; color: var(--jc-ink-2); font-size: 11px; white-space: nowrap; }
.person-total strong { color: var(--jc-brand); font-size: 14px; }
.person-sources { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 6px; margin: 13px 0; }
.person-sources > div { padding: 8px 4px; text-align: center; border-radius: 7px; background: var(--source-light); }
.person-sources dt { font-size: 11px; color: var(--source-ink); }
.person-sources dd { margin: 3px 0 0; color: var(--source-ink); font-size: 19px; line-height: 1.15; font-weight: 650; }
.person-sources dd.zero { font-weight: 500; }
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
  .engineer-summary { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .engineer-grid { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .workload-panel, .completion-panel { padding: 15px 17px; }
  .completion-ring { width: 89px; height: 89px; }
  .ring-label { width: 74px; height: 74px; }
  .ring-label strong { font-size: 20px; }
}
</style>
