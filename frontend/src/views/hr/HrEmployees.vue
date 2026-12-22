<template>
  <div class="staff">
    <section v-if="canWrite" ref="intake" class="intake jc-card" aria-label="录入员工档案">
      <div class="heading">
        <div>
          <h3>补录员工档案</h3>
          <p>新档案需匹配已有账号，填写工号和入职日期。更新时留空的字段不变。</p>
        </div>
        <el-button v-if="plan && !pending" @click="clear">继续录入</el-button>
      </div>
      <template v-if="!plan">
        <div class="options" role="group" aria-label="录入方式">
          <button v-for="item in options" :key="item.key" type="button" :disabled="busy"
            :aria-pressed="mode === item.key" @click="mode = item.key; warning = ''">
            <el-icon><component :is="item.icon" /></el-icon>{{ item.name }}
          </button>
          <WecomImport destination="roster" :disabled="busy" @roster="receive" />
        </div>
        <template v-if="mode === 'file'">
          <HrFilePicker v-model="files" :busy="busy" :failed="!!warning" accept=".xlsx,.csv" roster
            title="选择或拖入员工登记表" tip="Excel（.xlsx）或 CSV，共 1,000 行、20 份，每份 10 MB，合计 50 MB" />
          <p>表头可包含姓名、企微 ID、工号、入职日期、学历、用工类型等。<button class="link" type="button" @click="downloadTemplate">下载空白模板</button></p>
        </template>
        <el-input v-else-if="mode === 'text'" v-model="text" type="textarea" aria-label="单人资料" :rows="4" :disabled="busy"
          placeholder="每次填写一人，例如「姓名：张三，工号：JC001，入职日期：2026-02-01，学历：本科」" />
        <RosterFields v-else v-model="form" :disabled="busy" :locked="editing" />
        <div class="foot">
          <span v-if="warning" role="alert">{{ warning }}</span>
          <small v-else>先匹配员工并核对差异，确认后才会写入。</small>
          <el-button v-if="editing && mode === 'form'" :disabled="busy" @click="clear">取消编辑</el-button>
          <el-button type="primary" :disabled="!ready" :loading="busy" @click="preview">预览变更</el-button>
        </div>
      </template>
      <RosterReview v-else :key="plan.id" :initial="plan" @updated="receive" />
    </section>

    <section v-loading="loading" class="directory jc-card" aria-label="已建档员工">
      <div class="heading">
        <h3>员工档案 <small>{{ rows.length }} 人</small></h3>
        <el-input v-model="query" clearable aria-label="筛选员工" placeholder="姓名、工号、部门或企微 ID" />
      </div>
      <div v-if="failure" class="empty" role="alert">{{ failure }} <el-button link @click="load">重试</el-button></div>
      <div v-else-if="!loading && !filtered.length" class="empty">
        <el-icon><User /></el-icon>
        <b>{{ query ? '没有匹配的员工' : '当前范围还没有员工档案' }}</b>
        <p v-if="!query">{{ canWrite ? '可以批量上传登记表，也可以录入一名员工的资料。' : '有新档案后会显示在这里。' }}</p>
      </div>
      <details v-for="employee in pageRows" :key="employee.user_id" class="person">
        <summary>
          <strong>{{ employee.name }}</strong>
          <span>{{ employee.employee_no || '未填工号' }}</span>
          <span>{{ [employee.dept_name, employee.position].filter(Boolean).join(' · ') }}</span>
          <small>{{ employee.leave_date ? '离职 ' + employee.leave_date : '入职 ' + (employee.hire_date || '—') }}</small>
          <el-icon><ArrowDown /></el-icon>
        </summary>
        <dl>
          <div v-for="[key, label] in rosterFields" :key="key">
            <dt>{{ label }}</dt><dd>{{ employee[key] ?? '—' }}</dd>
          </div>
        </dl>
        <el-button v-if="canWrite && !pending" type="primary" plain size="small" :disabled="busy" @click="edit(employee)">编辑档案</el-button>
      </details>
      <el-pagination v-if="filtered.length > 20" v-model:current-page="page" :page-size="20" :total="filtered.length"
        :pager-count="5" size="small" layout="prev, pager, next" />
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowDown, Document, EditPen, Upload, User } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { canRoster, rosterFields, rosterInput } from './roster'
import WecomImport from '@/components/WecomImport.vue'
import HrFilePicker from './HrFilePicker.vue'
import RosterFields from './RosterFields.vue'
import RosterReview from './RosterReview.vue'

const auth = useAuth()
const canWrite = computed(() => canRoster(auth))
const options = [
  { key: 'file', name: '上传表格', icon: Upload }, { key: 'text', name: '粘贴文字', icon: Document },
  { key: 'form', name: '填写表单', icon: EditPen },
]
const mode = ref('file'), text = ref(''), files = ref([]), form = ref(rosterInput())
const plan = ref(null), editing = ref(false), busy = ref(false)
const warning = ref(''), loading = ref(false), failure = ref('')
const rows = ref([]), page = ref(1), query = ref('')
const pending = computed(() => plan.value && (plan.value.state || 'pending') === 'pending')
const ready = computed(() => mode.value === 'file' ? !!files.value.length : mode.value === 'text' ? !!text.value.trim() : Object.values(form.value).some(Boolean))
const filtered = computed(() => {
  const key = query.value.trim().toLowerCase()
  return key ? rows.value.filter(row => [row.name, row.employee_no, row.userid, row.dept_name].some(v => v?.toLowerCase().includes(key))) : rows.value
})
const pageRows = computed(() => filtered.value.slice((page.value - 1) * 20, page.value * 20))
watch(query, () => { page.value = 1 })
let seq = 0, disposed = false
function clear() {
  plan.value = null
  files.value = []
  text.value = warning.value = ''
  editing.value = false
  form.value = rosterInput()
}
function receive(next) {
  if (!canWrite.value || disposed) return
  plan.value = next
}
const intake = ref()
function edit(employee) {
  clear()
  editing.value = true
  mode.value = 'form'
  form.value = rosterInput(employee)
  nextTick(() => intake.value?.scrollIntoView({ block: 'start' }))
}
function csv(row) {
  const lines = [rosterFields.map(([, label]) => label.replace('企微 ID', '企微ID')).join(',')]
  if (row) lines.push(rosterFields.map(([key]) => '"' + row[key].replaceAll('"', '""') + '"').join(','))
  return new File(['\uFEFF' + lines.join('\r\n') + '\r\n'], '员工档案.csv', { type: 'text/csv;charset=utf-8' })
}
function downloadTemplate() {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(csv())
  a.download = '员工档案模板.csv'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
async function preview() {
  if (!canWrite.value || busy.value || !ready.value) return
  busy.value = true
  warning.value = ''
  const body = new FormData()
  if (mode.value === 'text') body.append('text', text.value.trim())
  else if (mode.value === 'form') body.append('file', csv(form.value))
  else files.value.forEach(file => body.append('file', file))
  try {
    const result = await api.post('/hr/roster/preview', body, { silent: true, timeout: 120000 })
    if (!disposed && canWrite.value) { clear(); receive(result) }
  } catch (e) { warning.value = e.message || '预览失败，请核对后重试。' }
  finally { busy.value = false }
}
async function load() {
  const id = ++seq
  if (!auth.hasSection('hr', 'employees')) return
  loading.value = true
  failure.value = ''
  try {
    const result = await api.get('/hr/employees', {}, { silent: true })
    if (id === seq) rows.value = result
  } catch (e) { if (id === seq) { rows.value = []; failure.value = e.message } }
  finally { if (id === seq) loading.value = false }
}
onMounted(load)
useBusinessRefresh(load)
watch(canWrite, value => { if (!value) clear() })
onBeforeUnmount(() => { disposed = true; seq++; clear(); rows.value = [] })
</script>

<style scoped>
.staff { display: grid; gap: 18px; grid-template-columns: minmax(0, 1fr); container-type: inline-size; }
.intake, .directory { padding: 20px; min-width: 0; scroll-margin-top: 70px; overflow-wrap: anywhere; }
h3 { font-size: 16px; color: var(--jc-ink); margin: 0; line-height: 1.6; }
small, p { font-size: 13px; color: #657185; font-weight: 400; margin: 4px 0 0; line-height: 1.65; }
.heading, .options, .foot { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.heading { justify-content: space-between; margin-bottom: 14px; }
.heading .el-input { width: min(300px,100%); }
.options { gap: 5px; margin-bottom: 13px; }
button { font: inherit; cursor: pointer; }
.options button, .link { background: none; border: 0; color: var(--jc-brand); }
.options button { display: inline-flex; align-items: center; justify-content: center; gap: 5px; padding: 8px 12px; border-radius: 8px; color: #566278; font-size: 13px; }
.options button:hover, .options button[aria-pressed=true] { background: #ebf0fa; color: var(--jc-brand); }
.empty { display: grid; justify-items: center; width: 100%; gap: 6px; padding: 28px 10px; border-radius: 10px; background: #f8faff; border: 1px dashed #bfcee5; color: #31466a; line-height: 1.55; }
.empty .el-icon { font-size: 26px; color: #395583; }
.foot { justify-content: flex-end; margin-top: 12px; }
.foot > span, .foot small { margin-right: auto; }
.foot > span { color: var(--jc-down); }
.foot .el-button { margin: 0; }
.person { padding: 14px 0; border-top: 1px solid #eaedf1; }
.person summary { display: grid; grid-template-columns: 1fr 1fr 2fr 1fr 20px; gap: 10px; align-items: center; cursor: pointer; color: #586577; }
.person strong, dd { color: #243450; }
.person summary::-webkit-details-marker { display: none; }
.person[open] .el-icon { transform: rotate(180deg); }
.person dl { display: grid; grid-template-columns: repeat(auto-fit,minmax(min(135px,100%),1fr)); gap: 14px; background: #f7f9fc; padding: 14px; border-radius: 9px; }
dt { font-size: 12px; color: #6e7785; }
dd { margin: 4px 0 0; }
@container (max-width: 620px) {
  .intake, .directory { padding: 14px; }
  .options button { padding: 8px 6px; font-size: 12px; gap: 2px; min-height: 38px; }
  .options button .el-icon { display: none; }
  .person summary { grid-template-columns: 1fr 1fr 16px; }
  .person summary .el-icon { grid-column: 3; grid-row: 1; }
  .person summary small { margin: 0; }
}
</style>
