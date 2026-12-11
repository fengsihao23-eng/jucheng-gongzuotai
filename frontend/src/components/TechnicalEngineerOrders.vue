<template>
  <section class="jc-card engineer-orders" aria-labelledby="engineer-orders-title" v-loading="loading">
    <header class="engineer-header">
      <h2 id="engineer-orders-title">技术工程师月度任务</h2>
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

    <div v-if="report?.people.length" class="engineer-table-wrap" role="region" aria-label="技术工程师月度任务统计表" tabindex="0">
      <table class="engineer-table" aria-labelledby="engineer-orders-title">
        <colgroup><col class="name-col" /><col /><col /><col /><col class="completed-col" /><col class="rate-col" /></colgroup>
        <thead>
          <tr>
            <th scope="col">技术工程师</th>
            <th scope="col">运营项目月度任务数量</th>
            <th scope="col">重点项目月度任务数量</th>
            <th scope="col">一般项目月度任务数量</th>
            <th scope="col">已完成任务数量</th>
            <th scope="col">完成率</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="person in report.people" :key="person.user_id">
            <th scope="row">{{ person.name }}</th>
            <td class="jc-num">{{ person.operations_count }}</td>
            <td class="jc-num">{{ person.key_count }}</td>
            <td class="jc-num">{{ person.general_count }}</td>
            <td class="jc-num completed">{{ person.completed_count }}</td>
            <td class="jc-num">{{ percent(person.completion_rate) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <el-empty v-else-if="report" description="人员名单为空" :image-size="64" />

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
import { onBeforeUnmount, ref } from 'vue'
import { InfoFilled, Plus } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { percent } from '@/utils/format'

defineProps({ report: Object, loading: Boolean })
const emit = defineEmits(['updated'])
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
.engineer-orders { min-width: 0; min-height: 116px; }
.engineer-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; padding: 14px 18px; }
.engineer-header h2 { margin: 0; font-size: 17px; font-weight: 650; }
.engineer-actions { display: flex; align-items: center; gap: 12px; }
.engineer-table-wrap { overflow-x: auto; border-top: 1px solid var(--jc-line); }
.engineer-table { width: 100%; min-width: 830px; table-layout: fixed; border-collapse: collapse; font-size: 13px; }
.name-col { width: 14%; }
.completed-col { width: 15%; }
.rate-col { width: 11%; }
.engineer-table :is(td, th) { padding: 12px 10px; text-align: center; border-right: 1px solid var(--jc-line-2); }
.engineer-table tr > :last-child { border-right: none; }
.engineer-table thead th { color: var(--jc-ink-2); background: var(--jc-surface-2); font-weight: 600; }
.engineer-table tbody tr { border-top: 1px solid var(--jc-line-2); }
.engineer-table tbody th { font-weight: 550; }
.engineer-table tbody tr:hover { background: var(--jc-brand-50); }
.completed { color: var(--jc-up); font-weight: 600; }
.rules { margin: 0; padding-left: 18px; line-height: 1.6; }
.rules li + li { margin-top: 5px; }
.candidate-select { width: 100%; }
</style>
