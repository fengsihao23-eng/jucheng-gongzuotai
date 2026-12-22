<template>
  <section v-if="visible" class="fleet" aria-label="车辆管理" data-audit-private>
    <header>
      <div class="heading">
        <h2>车辆管理</h2>
        <span class="muted">{{ fleet.length }} 辆车 · {{ active.length }} 辆在用</span>
      </div>
      <div class="tools">
        <el-button v-if="assistant.available && data" @click="ask()">小聚分析</el-button>
        <el-button v-if="data" :loading="exporting" :disabled="loading" :icon="Download" @click="download">导出</el-button>
        <el-button v-if="write" :disabled="loading" @click="edit()">新增车辆</el-button>
        <el-button v-if="write && active.length" :disabled="loading" type="primary" :icon="Plus" @click="record()">登记记录</el-button>
      </div>
    </header>
    <div class="filterbar" aria-label="统计筛选">
      <el-select v-model="vehicleId" filterable aria-label="筛选车辆" placeholder="全部车辆" @change="selectVehicle">
        <el-option label="全部车辆" :value="0" />
        <el-option v-for="v in fleet" :key="v.id" :value="v.id" :label="[v.plate,v.keeper_name,v.active ? '' : '已停用'].filter(Boolean).join(' · ')" />
      </el-select>
      <input class="month-select" aria-label="指定月份" type="month" :value="month" @change="pickMonth($event.target.value)" />
      <div class="dates">
        <input aria-label="开始日期" type="date" v-model="start" @change="applyRange" />
        <span>至</span>
        <input aria-label="结束日期" type="date" v-model="end" @change="applyRange" />
      </div>
      <div class="periods">
        <button type="button" v-for="p in periods" :key="p.label" :aria-pressed="start === p.start && end === p.end" @click="selectRange(p)">{{ p.label }}</button>
      </div>
      <button type="button" class="link reload" :disabled="loading" @click="load"><el-icon><Refresh /></el-icon>刷新</button>
    </div>
    <div v-if="problem" class="failure jc-card" role="alert">
      <b>{{ problem }}</b>
      <el-button v-if="vehicleId" @click="selectVehicle(0)">返回全部车辆</el-button>
      <el-button @click="load">重新查询</el-button>
    </div>
    <div v-else-if="loading && !data" class="jc-card loading"><el-skeleton :rows="6" animated /></div>
    <template v-else-if="data">
      <div v-if="changedRange" class="range-warn" role="alert">请选择完整且不超过两年的日期范围。当前统计仍为 {{ data.start }} 至 {{ data.end }}。</div>
      <section class="numbers" aria-label="本期汇总" v-loading="loading">
        <button v-for="metric in metrics" :key="metric.label" type="button" @click="show(metric.view,metric.filter)">
          <div class="metric-label"><el-icon><component :is="metric.icon" /></el-icon>{{ metric.label }}</div>
          <b>{{ metric.value }}</b><span v-if="metric.unit"> {{ metric.unit }}</span>
          <small>{{ metric.note }}</small>
        </button>
      </section>
      <div class="sync" :class="{ review: unmatchedCount }">
        <span><i :class="{ seen:data.sync.enabled }" />审批 {{ data.sync.source_count || 0 }} 笔 · {{ data.sync.enabled ? '自动同步' : '定时同步未启用' }}</span>
        <span v-if="data.sync.last_at">最近更新 {{ datetime(data.sync.last_at) }}</span>
        <button v-if="unmatchedCount" type="button" @click="show('approval','unmatched')">待关联 {{ unmatchedCount }} 笔 <el-icon><ArrowRight /></el-icon></button>
      </div>
      <VehicleIntake v-if="canMatch" ref="intake" :data="data" :vehicle-id="vehicleId"
        :disabled="loading || !!action" @refresh="announceBusinessChange" @opened="dismissFeedback" />
      <nav aria-label="车辆视图">
        <button v-for="item in views" :key="item.id" type="button" :aria-pressed="view === item.id" @click="show(item.id)">{{ item.name }}</button>
      </nav>

      <template v-if="view === 'fleet'">
        <FleetStats v-if="fleet.length || data.approvals.length" :data="data" :alerts="alerts" @open="focusVehicle" />
        <section ref="cards" class="catalog" aria-label="车辆档案">
          <div class="heading">
            <h3>车辆档案</h3>
            <el-input v-model="keyword" clearable aria-label="查找档案" placeholder="车牌、尾号、车型或责任人" />
          </div>
          <div v-if="!shownVehicles.length" class="empty jc-card">
            <el-icon><Van /></el-icon>
            <b>{{ keyword || vehicleId ? '没有符合条件的车辆' : '暂无可查看的车辆档案' }}</b>
            <p v-if="!keyword && !vehicleId">{{ write ? '添加车牌、责任人和保险年检日期，开始跟踪车辆费用和提醒。' : '新增车辆后，可在这里查看车辆计划与使用情况。' }}</p>
            <el-button v-if="keyword || vehicleId" @click="keyword = ''; selectVehicle(0)">清除筛选</el-button>
            <el-button v-else-if="write" type="primary" @click="edit()">新增第一辆车</el-button>
          </div>
          <div class="grid">
            <article v-for="v in shownVehicles" :key="v.id" class="vehicle jc-card" :class="{ inactive: !v.active }">
              <div class="heading">
                <button type="button" class="plate" @click="focusVehicle(v.id)">{{ v.plate }}</button>
                <StatusPill :text="v.active ? '在用' : '已停用'" :tone="v.active ? 'up' : ''" />
                <StatusPill v-if="v.auto_created" text="自动建档" tone="brand" />
                <button v-if="write" type="button" class="link edit" @click="edit(v)">编辑档案</button>
              </div>
              <p class="identity">{{ [v.model, v.keeper_id ? v.keeper_name : '责任人待确认', v.dept_name].filter(Boolean).join(' · ') }}</p>
              <div class="odo"><el-icon><Odometer /></el-icon> {{ v.odometer == null ? '里程待补充' : km(v.odometer) }}</div>
              <button v-if="intake?.profileIds.has(v.id)" type="button" class="complete" :disabled="loading" @click="intake.forVehicle(v.id)">
                补充档案资料 <el-icon><ArrowRight /></el-icon>
              </button>
              <dl>
                <div v-for="field in dueFields" :key="field.key">
                  <dt>{{ field.name }}</dt><dd>{{ field.key === 'next_service_km' ? km(v[field.key]) : v[field.key] || '未设置' }}</dd>
                  <span v-if="vehicleAlerts[v.id]?.[field.kind]" :class="noticeTone(vehicleAlerts[v.id][field.kind])">{{ alertText(vehicleAlerts[v.id][field.kind]) }}</span>
                </div>
              </dl>
              <small>提前 {{ v.remind_days }} 天或 {{ count(v.remind_km) }} 公里提醒</small>
              <small v-if="v.keeper_id && v.can_receive_alerts === false && v.active" class="warn">责任人暂无车辆权限，提醒仅在本模块显示。</small>
              <p v-if="v.note" class="muted">{{ v.note }}</p>
              <div class="actions">
                <button class="link" type="button" @click="drill(v.id)">查看明细</button>
                <template v-if="v.active && write">
                  <button class="link" type="button" @click="record('fuel',v)">加油</button>
                  <button class="link" type="button" @click="record('service',v)">保养</button>
                  <button class="link" type="button" @click="record('mileage',v)">更新里程</button>
                </template>
                <button class="link toggle" v-if="write" type="button" @click="action = {mode:'toggle',vehicle:v}">{{ v.active ? '停用' : '启用' }}</button>
              </div>
            </article>
          </div>
        </section>
      </template>
      <FleetStats v-else-if="view === 'stats'" full :data="data" :alerts="alerts" @open="focusVehicle" />
      <FleetRecords v-else :key="view + '-' + filterKey" :data="data" :approvals="view === 'approval'" :initial="recordFilter" :write="write" :can-match="canMatch" :grouped="intake?.sourceNumbers"
        @review="intake?.forApproval($event)" @action="action = $event" />
      <VehicleEditor v-if="action && write" :action="action" :data="data" @close="action = null" @reload="action = null; load()" @saved="saved" />
    </template>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, Bell, Coin, Download, Odometer, Plus, Refresh, Van } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import dayjs from 'dayjs'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { announceBusinessChange, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime, money } from '@/utils/format'
import FleetStats from './vehicles/FleetStats.vue'
import FleetRecords from './vehicles/FleetRecords.vue'
import VehicleEditor from './vehicles/VehicleEditor.vue'
import VehicleIntake from './vehicles/VehicleIntake.vue'
import { alertText, count, km, noticeTone } from './vehicles/fleet'

const intake = ref(null)
const auth = useAuth(), assistant = useAssistant(), route = useRoute(), router = useRouter()
const views = [
  { id:'fleet', name:'概况与档案' }, { id:'event', name:'费用与里程' },
  { id:'approval', name:'用车与费用审批' }, { id:'stats', name:'月度与单车统计' },
]
const dueFields = [
  { key:'insurance_due', kind:'insurance', name:'保险到期' },
  { key:'inspection_due', kind:'inspection', name:'年检到期' },
  { key:'service_due', kind:'service', name:'下次保养' },
  { key:'next_service_km', kind:'service_km', name:'保养里程' },
]
const visible = computed(() => auth.hasSection('hr', 'vehicles'))
const data = ref(null), action = ref(null), loading = ref(false), exporting = ref(false), problem = ref('')
const view = ref('fleet'), start = ref(''), end = ref(''), vehicleId = ref(0), today = ref(dayjs())
const recordFilter = ref('all'), filterKey = ref(0), keyword = ref(''), cards = ref()
const format = d => d.format('YYYY-MM-DD')
const periods = computed(() => {
  const anchor = today.value, last = format(anchor.endOf('month'))
  return [
    {label:'本月',start:format(anchor.startOf('month')),end:last},
    {label:'上月',start:format(anchor.subtract(1,'month').startOf('month')),end:format(anchor.subtract(1,'month').endOf('month'))},
    {label:'近半年',start:format(anchor.subtract(5,'month').startOf('month')),end:last},
    {label:'今年',start:format(anchor.startOf('year')),end:last},
  ]
})
const month = computed(() => start.value && start.value.endsWith('-01') && end.value === format(dayjs(start.value).endOf('month')) ? start.value.slice(0,7) : '')
function pickMonth(value) {
  if (value) selectRange({start:value + '-01', end:format(dayjs(value + '-01').endOf('month'))})
}
const validRange = computed(() => start.value && end.value && start.value <= end.value && !dayjs(end.value).isAfter(dayjs(start.value).add(2,'year')))
const changedRange = computed(() => !loading.value && data.value && !validRange.value)
const fleet = computed(() => data.value?.vehicles || [])
const active = computed(() => fleet.value.filter(v => v.active))
const write = computed(() => visible.value && auth.can('hr:write') && data.value?.can_write === true)
const canMatch = computed(() => write.value && data.value.can_match && auth.profile?.data_scope === 'all')
const shownVehicles = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return fleet.value.filter(v => (!vehicleId.value || v.id === vehicleId.value) &&
    (!q || [v.plate,v.model,v.keeper_name,v.dept_name].some(value => value?.toLowerCase().includes(q))))
})
const priorities = { overdue:0,today:1,upcoming:2 }
const alerts = computed(() => [...(data.value?.alerts || [])].sort((a,b) =>
  priorities[a.state] - priorities[b.state] || (a.due_on || 'z').localeCompare(b.due_on || 'z')))
const vehicleAlerts = computed(() => {
  const map = {}
  for (const a of alerts.value) (map[a.vehicle_id] ||= {})[a.kind] = a
  return map
})
const unmatchedCount = computed(() => data.value?.totals.unmatched || 0)
const metrics = computed(() => {
  const t = data.value.totals
  return [
    { icon:Coin,label:'本期费用',value:money(t.expense_total),note:'审批中 ' + money(t.pending_amount),view:'stats' },
    { icon:Odometer,label:'实际加油',value:count(t.fuel_liters),unit:'升',note:t.fuel_count + ' 次 · 油费 ' + money(t.fuel_amount),view:'event',filter:'fuel' },
    { icon:Van,label:'用车申请',value:t.use_count,unit:'笔',note:'已通过 ' + t.approved_uses + ' 笔 · 申请 ' + km(t.requested_km),view:'approval',filter:'use' },
    { icon:Bell,label:'当前提醒',value:alerts.value.length,unit:'项',note:'已逾期 ' + alerts.value.filter(a=>a.state === 'overdue').length + ' 项',view:'fleet' },
  ]
})
function show(next,filter='all') {
  recordFilter.value = filter
  filterKey.value++
  view.value = next
}
function edit(vehicle) { action.value = {mode:'vehicle',vehicle} }
function record(kind='fuel', vehicle = active.value.find(v => v.id === vehicleId.value) || (active.value.length === 1 ? active.value[0] : null)) {
  action.value = {mode:'event',kind,vehicle}
}
function ask() {
  const plate = fleet.value.find(v => v.id === vehicleId.value)?.plate || '全部可见车辆'
  assistant.openDraft('请分析车辆管理中 ' + plate + ' 在 ' + data.value.start + ' 至 ' + data.value.end +
    ' 的费用、加油记录、用车申请和待关联审批，排除重复计费，列出即将到期的保险、年检、保养和里程提醒。')
}
let sequence = 0, controller, feedback, disposed = false
function dismissFeedback() { feedback?.close() }
watch(action, value => { if (value) dismissFeedback() })
const params = () => ({
  start:validRange.value ? start.value : data.value?.start,
  end:validRange.value ? end.value : data.value?.end,
  vehicle_id:vehicleId.value || undefined,
})
async function load() {
  if (disposed || !visible.value) return
  const id = ++sequence
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  problem.value = ''
  try {
    const query = params()
    const result = await api.get('/hr/vehicles',query,{silent:true,signal:controller.signal})
    if (id !== sequence || !visible.value) return
    if (!query.start) today.value = dayjs(result.start)
    start.value = result.start
    end.value = result.end
    data.value = result
    if (!write.value) action.value = null
  } catch (e) {
    if (id !== sequence) return
    data.value = action.value = null
    problem.value = e.message || '车辆数据加载失败，请重试。'
  } finally { if (id === sequence) loading.value = false }
}
function selectRange(range) { start.value = range.start; end.value = range.end; applyRange() }
function applyRange() { if (validRange.value) load() }
function selectVehicle(id) {
  keyword.value = ''
  const query = { ...route.query, tab:'vehicles', vehicle:id || undefined }
  if (Number(route.query.vehicle || 0) === id) return
  vehicleId.value = id
  router.replace({ query })
}
function focusVehicle(id) {
  selectVehicle(id)
  show('fleet')
  nextTick(() => cards.value?.scrollIntoView({block:'start'}))
}
function drill(id) { selectVehicle(id); show('event') }
async function download() {
  if (loading.value || exporting.value || !data.value) return
  exporting.value = true
  try { await api.download('/hr/vehicles/export', { ...params(), start:data.value.start, end:data.value.end },
    '车辆管理_' + data.value.start + '_' + data.value.end + '.xlsx') }
  catch { /* 下载失败由统一客户端提示 */ }
  finally { exporting.value = false }
}
function saved(result) {
  const mode = action.value?.mode
  action.value = null
  if (mode === 'event' && result.occurred_on && (result.occurred_on < start.value || result.occurred_on > end.value)) {
    start.value = format(dayjs(result.occurred_on).startOf('month'))
    end.value = format(dayjs(result.occurred_on).endOf('month'))
  }
  feedback?.close()
  feedback = ElMessage.success(mode === 'match' ? '审批关联已更新' : mode === 'event' ? '车辆记录已保存' : '车辆档案已更新')
  if (mode === 'vehicle') {
    keyword.value = ''
    if (vehicleId.value && result.id !== vehicleId.value) selectVehicle(result.id)
  }
  announceBusinessChange()
}
watch(() => route.query.vehicle, value => {
  const target = Number(value || 0)
  if (target && target !== vehicleId.value) show('fleet')
  vehicleId.value = Number.isSafeInteger(target) && target > 0 ? target : 0
  action.value = null
  keyword.value = ''
  load()
}, { immediate:true })
useBusinessRefresh(load)
onBeforeUnmount(() => { feedback?.close(); disposed = true; sequence++; controller?.abort(); action.value = data.value = null })
</script>

<style scoped>
.fleet { container-type:inline-size; display:grid; grid-template-columns:minmax(0,1fr); gap:14px; min-width:0; color:#212c3f; overflow-wrap:anywhere; }
header,.heading,.tools,.filterbar,.dates,.periods,.sync,nav,.metric-label,.actions,.odo,.failure { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
header { justify-content:space-between; }
h2,h3,p { margin:0; }
h2 { font-size:21px; letter-spacing:.02em; }
h3 { font-size:16px; }
:where(button:not(.el-button)) { border:0; background:transparent; padding:0; font:inherit; color:inherit; cursor:pointer; }
button:disabled { cursor:default; }
button:focus-visible { outline:2px solid #5d7ab6; outline-offset:2px; }
.tools { gap:7px; }
.tools .el-button { margin:0; border-radius:8px; }
.muted,.identity,small,.sync { color:#667386; font-size:13px; }
.loading,.failure { padding:26px; }
.failure,.down { color:var(--jc-down); }
.warn,.range-warn { color:#956119; }
.filterbar { padding:12px 14px; background:#fff; border-radius:11px; border:1px solid var(--jc-line); gap:14px; }
.filterbar .el-select { width: min(225px,100%); }
.dates { flex-wrap:nowrap; gap:6px; max-width:100%; color:#697386; font-size:12px; }
.month-select,.dates input { appearance:none; min-width:0; height:33px; padding:0 7px; font-size:13px; background:#fff; color:#344256; border:1px solid var(--jc-line); border-radius:7px; }
.periods { gap:2px; }
.periods button { padding:7px 10px; font-size:13px; border-radius:7px; color:#566378; }
.periods button[aria-pressed=true],.periods button:hover { background:var(--jc-brand-50); color:var(--jc-brand); }
.link { display:inline-flex; align-items:center; gap:5px; color:var(--jc-brand); font-size:13px; }
.link:hover,.sync button:hover { text-decoration:underline; }
.reload,.edit,.toggle { margin-left:auto; }
.numbers { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.numbers button { border:1px solid var(--jc-line); background:#fff; text-align:left; padding:16px; border-radius:12px; color:#273449; min-width:0; transition:border-color .2s; }
.numbers button:hover { border-color:#9aaaca; }
.metric-label { font-size:13px; gap:7px; color:#536178; margin-bottom:10px; }
.metric-label .el-icon { color:#345da4; font-size:17px; }
.numbers button:last-child .el-icon { color:#af772d; }
.numbers b { font-size:clamp(21px,2.45cqw,30px); font-weight:600; line-height:1.3; letter-spacing:-.025em; }
.numbers b + span { margin-left:3px; }
.numbers small { display:block; margin-top:7px; font-size:12px; }
.numbers > button:first-child { background:#1b3275; border-color:#1b3275; color:white; }
.numbers button:first-child :is(.metric-label,.el-icon,small) { color:#e2ecff; }
.sync { padding-inline:5px; font-size:12px; }
.sync i { display:inline-block; height:7px; width:7px; background:#939bab; border-radius:50%; margin-right:5px; }
.sync i.seen { background:#398264; }
.sync button { display:flex; align-items:center; gap:6px; font-size:13px; color:#885413; margin-left:auto; }
.sync.review { border-radius:9px; background:#fff8e9; border:1px solid #f1e2bd; padding:10px 14px; }
nav { gap:18px; border-bottom:1px solid var(--jc-line); }
nav button { padding:5px 4px 10px; border-bottom:2px solid transparent; font-size:14px; color:#5b6574; }
nav button[aria-pressed=true] { border-color:var(--jc-brand); color:var(--jc-brand); font-weight:600; }
.catalog { scroll-margin-top:70px; }
.catalog > .heading { margin:6px 0 14px; justify-content:space-between; }
.catalog .el-input { width:min(280px,100%); }
.grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(342px,100%),1fr)); gap:14px; }
.vehicle { min-width:0; padding:18px; }
.plate { color:#233f82; font-weight:650; letter-spacing:.035em; font-size:17px; }
.identity { margin:7px 0 14px; }
.odo { font-size:20px; color:#243a5b; font-weight:600; gap:7px; }
.odo .el-icon { color:#7891ae; }
dl { display:grid; gap:9px; padding-block:13px; margin:12px 0 10px; border-block:1px solid var(--jc-line-2); }
dl > div { display:flex; align-items:center; flex-wrap:wrap; gap:4px 13px; font-size:13px; }
dt { color:#6e7683; }
dd { margin:0; }
dl span { margin-left:auto; font-size:12px; }
.vehicle small { display:block; line-height:1.7; font-size:12px; }
.vehicle p.muted { margin-top:8px; }
.complete { display:inline-flex; align-items:center; gap:6px; border-radius:7px; background:#eef3fd; padding:7px 11px; margin-top:12px; font-size:13px; color:var(--jc-brand); }
.complete:hover { background:#e1eafc; }
.actions { margin-top:12px; gap:8px 14px; }
.actions .link { padding:4px 0; }
.toggle { color:#777e8a; }
.inactive { background:#fafafa; }
.empty { text-align:center; padding:45px 15px; display:grid; justify-items:center; gap:12px; }
.empty .el-icon { color:#718bb5; font-size:35px; }
.empty p { color:#657286; }
@container (max-width: 860px) {
  .numbers { grid-template-columns:repeat(2,minmax(0,1fr)); gap:9px; }
  .filterbar { gap:10px; }
}
@container (max-width: 570px) {
  .filterbar .el-select,.catalog .el-input { width:100%; }
  .filterbar :deep(.el-select__wrapper) { min-height:38px; }
  .filterbar { padding:11px; }
  .dates { width:100%; }
  .month-select { width:100%; height:36px; }
  .dates input { flex:1; min-height:36px; padding-inline:4px; width:40%; font-size:12px; }
  .tools { width:100%; gap:6px; }
  .tools .el-button,.periods button { min-height:36px; padding-inline:9px; font-size:12px; }
  .numbers button { padding:12px; }
  .numbers b { font-size:clamp(17px,5.8cqw,23px); }
  .sync button { margin-left:0; }
  nav { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:5px; border:0; }
  nav button { font-size:13px; padding:9px 4px; border-radius:8px; background:#fff; border:1px solid var(--jc-line); }
  nav button[aria-pressed=true] { background:#edf2ff; border-color:#acc0e1; }
  .vehicle { padding:14px; }
  .actions .link { min-height:34px; }
}
@container (max-width: 350px) {
  .tools { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); }
  .periods button { padding-inline:7px; }
}
</style>