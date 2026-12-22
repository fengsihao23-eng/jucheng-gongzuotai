<template>
  <el-dialog :model-value="true" append-to-body class="vehicle-editor" align-center
    :title="title" width="min(620px, 96vw)" :close-on-click-modal="false" :close-on-press-escape="!busy"
    :show-close="!busy" @update:model-value="value => !value && !busy && emit('close')">
    <div class="editor" data-audit-private>
      <template v-if="mode === 'vehicle'">
        <div class="fields">
          <label>车牌号 <input v-model.trim="vehicle.plate" aria-label="车牌号" maxlength="24" placeholder="请填写完整车牌" /></label>
          <label>品牌及车型 <input v-model.trim="vehicle.model" aria-label="品牌及车型" maxlength="100" placeholder="选填" /></label>
          <div class="wide">
            <span>责任人</span>
            <el-select v-model="vehicle.keeper_id" filterable aria-label="责任人" placeholder="搜索姓名或部门">
              <el-option v-for="k in data.keepers" :key="k.id" :value="k.id" :label="[k.name,k.dept_name].filter(Boolean).join(' · ')" />
            </el-select>
            <p v-if="original.id && !vehicle.keeper_id" class="warn">责任人待确认，尚无法发送个人到期提醒。</p>
            <p v-if="keeper?.can_receive_alerts === false" class="warn">该责任人没有车辆管理权限。提醒仅在本模块显示，选择有权限的责任人才能接收站内和企业微信通知。</p>
          </div>
          <label>当前里程（公里）<input v-model="vehicle.odometer" aria-label="当前里程" type="number" min="0" step="1" inputmode="numeric" /></label>
          <label>下次保养里程（公里）<input v-model="vehicle.next_service_km" aria-label="下次保养里程" type="number" min="1" step="1" inputmode="numeric" /></label>
          <label>保险到期日<input v-model="vehicle.insurance_due" aria-label="保险到期日" type="date" /></label>
          <label>年检到期日<input v-model="vehicle.inspection_due" aria-label="年检到期日" type="date" /></label>
          <label>下次保养日期<input v-model="vehicle.service_due" aria-label="下次保养日期" type="date" /></label>
        </div>
        <h4>提前提醒</h4>
        <div class="fields">
          <label>提前天数<input v-model="vehicle.remind_days" aria-label="提前天数" type="number" min="0" step="1" inputmode="numeric" /></label>
          <label>提前公里数<input v-model="vehicle.remind_km" aria-label="提前公里数" type="number" min="0" step="1" inputmode="numeric" /></label>
          <label class="wide">档案备注<textarea v-model.trim="vehicle.note" aria-label="档案备注" rows="2" maxlength="500" /></label>
        </div>
      </template>
      <template v-else-if="mode === 'toggle'">
        <p>确认{{ original.active ? '停用' : '启用' }} <b>{{ original.plate }}</b> 吗？</p>
        <p class="muted">{{ original.active ? '停用后保留历史记录，不再新增车辆记录或发送到期提醒。' : '启用后可以继续登记里程、保养和加油，并按档案中的计划提醒。' }}</p>
      </template>
      <template v-else-if="mode === 'match'">
        <div class="summary">
          <b>{{ approval.category || approvalKinds[approval.kind] }} · {{ approval.sp_no }}</b>
          <p>{{ approval.occurred_on }} · {{ approval.applicant_name || '—' }} · {{ approval.status_name }}</p>
          <p>原审批车牌 <b>{{ approval.plate || '未填写' }}</b> · 当前车辆 {{ approval.vehicle_plate || '未关联' }}</p>
          <p v-if="approval.note">{{ approval.note }}</p>
        </div>
        <label class="field">关联车辆
          <el-select v-model="matchedId" aria-label="关联车辆" filterable placeholder="选择完整车牌，可输入尾号">
            <el-option v-if="['manual','shared'].includes(approval.match)" label="恢复自动匹配" :value="0" />
            <el-option v-for="v in candidates" :key="v.id" :label="displayVehicle(v)" :value="v.id" />
          </el-select>
        </label>
        <div v-if="suggestions.length" class="quick">
          <small>相同尾号</small>
          <button v-for="v in suggestions" :key="v.id" type="button" :aria-pressed="matchedId === v.id" @click="matchedId = v.id">{{ v.plate }} · {{ v.keeper_name }}</button>
        </div>
        <p class="warn" v-if="matchedId === 0">将移除人工关联，按当前车牌重新匹配。无法唯一匹配时会回到待关联列表。</p>
        <p v-else-if="matchedId" class="warn">请核对车牌和责任人。确认后，该审批将归入 {{ matchedVehicle?.plate }} 的统计。</p>
        <p v-else class="muted">请核对完整车牌，尤其是同一尾号对应多辆车的情况。</p>
      </template>
      <template v-else>
        <div class="fields">
          <div class="wide"><span>车辆</span>
            <el-select v-model="event.vehicle_id" aria-label="记录车辆" filterable :disabled="!!existing || !!approval" placeholder="按车牌查找" @change="clearSource">
              <el-option v-for="v in data.vehicles.filter(v => v.active || existing?.vehicle_id === v.id)" :key="v.id" :label="displayVehicle(v)" :value="v.id" />
            </el-select>
          </div>
          <div class="wide">
            <span>记录类型</span>
            <div class="quick">
              <button v-for="(label, key) in kinds" :key="key" :aria-pressed="event.kind === key" :disabled="kindLocked(key)" type="button" @click="changeKind(key)">{{ label }}</button>
            </div>
          </div>
          <div v-if="event.kind !== 'mileage' && (sources.length || event.source_sp_no)" class="wide">
            <span>已通过的审批</span>
            <el-select v-if="!existing && !approval" v-model="event.source_sp_no" clearable filterable aria-label="已通过的审批"
              placeholder="未关联，按独立记录计费" @change="selectSource">
              <el-option v-for="a in sources" :key="a.sp_no" :value="a.sp_no" :label="approvalLabel(a)" />
            </el-select>
            <p v-if="event.source_sp_no" class="summary">{{ source ? approvalLabel(source) : event.source_sp_no }}<br />{{ fixedAmount ? '费用已由审批计入，仅补充实际记录，不重复计费。' : '原单未列费用，按本次实录金额计费。' }}</p>
          </div>
          <label>发生日期<input type="date" v-model="event.occurred_on" aria-label="发生日期" /></label>
          <label>里程表读数（公里）<input v-model="event.odometer" type="number" min="0" step="1" inputmode="numeric" aria-label="里程表读数" :placeholder="selected?.odometer != null ? '当前 ' + count(selected.odometer) : '请按实际读数填写'" /></label>
          <label v-if="event.kind !== 'mileage'">金额（元）<input v-model="event.amount" type="number" min="0" step="0.01" inputmode="decimal" aria-label="金额" :disabled="fixedAmount" placeholder="0.00" /></label>
          <template v-if="event.kind === 'fuel'">
            <label>实加油量（升）<input v-model="event.liters" type="number" min="0" step="0.001" inputmode="decimal" aria-label="实加油量" placeholder="填写实际升数" /></label>
            <label>油品<input v-model.trim="event.fuel_type" aria-label="油品" maxlength="50" placeholder="例如 92 号汽油" /></label>
            <label>加油站<input v-model.trim="event.station" aria-label="加油站" maxlength="120" /></label>
          </template>
          <label v-else-if="event.kind !== 'mileage'">费用类别<input v-model.trim="event.category" aria-label="费用类别" maxlength="50" :placeholder="kinds[event.kind]" /></label>
          <template v-if="event.kind === 'service' && !existing">
            <label>下次保养日期<input v-model="event.service_due" type="date" aria-label="下次保养日期" /></label>
            <label>下次保养里程（公里）<input v-model="event.next_service_km" type="number" min="1" step="1" aria-label="下次保养里程" /></label>
            <small class="wide">填写后同步更新车辆保养计划，留空保留当前计划。</small>
          </template>
          <label class="wide">记录备注<textarea v-model.trim="event.note" aria-label="记录备注" rows="2" maxlength="500" /></label>
        </div>
        <label v-if="possibleDuplicate" class="duplicate">
          <input type="checkbox" v-model="separate" aria-label="确认是独立费用" />
          同日同金额已有审批或记录，请先核对来源。若确为另一笔独立费用，勾选后再保存。
        </label>
      </template>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
    </div>
    <template #footer>
      <el-button :disabled="busy" @click="emit('close')">取消</el-button>
      <el-button v-if="conflict" @click="emit('reload')">刷新数据</el-button>
      <el-button v-else type="primary" :loading="busy" :disabled="!allowed || (mode === 'match' && matchedId == null) || (possibleDuplicate && !separate)" @click="save">{{ confirmLabel }}</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import dayjs from 'dayjs'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { approvalKinds, approvalLabel, approved, count, eventRequestId, fuelApproval, kinds, missing } from './fleet'

const props = defineProps({ action: { type: Object, required: true }, data: { type: Object, required: true } })
const emit = defineEmits(['close', 'saved', 'reload'])
const auth = useAuth()
const { mode, event: existing, approval } = props.action
const original = props.action.vehicle || {}
const allowed = computed(() => props.data.can_write && auth.can('hr:write') && auth.hasSection('hr','vehicles') &&
  (mode !== 'match' || props.data.can_match && auth.profile?.data_scope === 'all'))
const title = {
  vehicle: original.id ? '编辑车辆档案' : '新增车辆', event: existing ? '编辑车辆记录' : approval && fuelApproval(approval) ? '补充实加记录' : '登记车辆记录',
  toggle: original.active ? '停用车辆' : '启用车辆', match: '核对审批关联',
}[mode]
const confirmLabel = { vehicle:'保存档案', event:'保存记录', toggle: original.active ? '确认停用' : '确认启用', match: '确认关联' }[mode]
const busy = ref(false), error = ref(''), conflict = ref(false)
const vehicle = ref({
  plate: original.plate || '', model: original.model || '', keeper_id: original.keeper_id || null, active: original.active ?? true,
  odometer: original.odometer ?? '', next_service_km: original.next_service_km ?? '', insurance_due: original.insurance_due || '',
  inspection_due: original.inspection_due || '', service_due: original.service_due || '', note: original.note || '',
  remind_days: original.remind_days ?? 30, remind_km: original.remind_km ?? 500,
})
const displayVehicle = v => [v.plate, v.keeper_name, v.model, v.active ? '' : '已停用'].filter(Boolean).join(' · ')
const keeper = computed(() => props.data.keepers?.find(k => k.id === vehicle.value.keeper_id))
const matchedId = ref(null)
const matchedVehicle = computed(() => props.data.vehicles.find(v => v.id === matchedId.value))
const suggestions = computed(() => {
  const tail = (approval?.plate || '').toUpperCase().replace(/[^A-Z0-9]/g,'').slice(-4)
  return tail.length >= 3 ? props.data.vehicles.filter(v => v.plate.toUpperCase().endsWith(tail)) : []
})
const candidates = computed(() => [...suggestions.value, ...props.data.vehicles.filter(v => !suggestions.value.includes(v))])
const event = ref({
  vehicle_id: existing?.vehicle_id || approval?.vehicle_id || original.id || null,
  kind: existing?.kind || props.action.kind || 'fuel',
  occurred_on: existing?.occurred_on || approval?.occurred_on || dayjs().format('YYYY-MM-DD'),
  amount: existing?.amount ?? approval?.amount ?? '', liters: existing?.liters ?? '', odometer: existing?.odometer ?? approval?.odometer ?? '',
  note: existing?.note || '', category: existing?.category || approval?.category || '',
  fuel_type: existing?.fuel_type || '', station: existing?.station || '', source_sp_no: existing?.source_sp_no || approval?.sp_no || '',
  service_due: '', next_service_km: '',
})
const selected = computed(() => props.data.vehicles.find(v => v.id === event.value.vehicle_id))
const sources = computed(() => props.data.approvals.filter(a => a.vehicle_id === event.value.vehicle_id && approved(a) && !a.event_id &&
  a.kind !== 'use' && (event.value.kind === 'fuel' ? fuelApproval(a) : !fuelApproval(a))))
const source = computed(() => props.data.approvals.find(a => a.sp_no === event.value.source_sp_no))
const fixedAmount = computed(() => !!event.value.source_sp_no && (source.value ? !missing(source.value.amount) : existing?.counted === false))
function kindLocked(key) {
  if (existing) return key !== existing.kind
  if (approval) return fuelApproval(approval) ? key !== 'fuel' : ['mileage','fuel'].includes(key)
  return false
}
function changeKind(key) {
  if (key === event.value.kind) return
  event.value.kind = key
  if (!approval) clearSource()
}
function clearSource() {
  if (event.value.source_sp_no) { event.value.amount = ''; event.value.category = '' }
  event.value.source_sp_no = ''
}
function selectSource(number) {
  const item = sources.value.find(a => a.sp_no === number)
  event.value.category = item?.category || ''
  event.value.amount = item?.amount ?? ''
  if (item) {
    event.value.occurred_on = item.occurred_on || event.value.occurred_on
    event.value.odometer = item.odometer ?? ''
  }
}
const separate = ref(false)
const possibleDuplicate = computed(() => {
  const e = event.value
  if (mode !== 'event' || e.kind === 'mileage' || e.source_sp_no || !(Number(e.amount) > 0)) return false
  const same = row => row.vehicle_id === e.vehicle_id && row.occurred_on === e.occurred_on && Number(row.amount) === Number(e.amount)
  return props.data.approvals.some(a => a.kind !== 'use' && approved(a) && same(a)) ||
    props.data.events.some(row => row.id !== existing?.id && same(row))
})
watch(event, () => { separate.value = false }, { deep: true })
let idempotency
function integer(value, label, optional = false) {
  if (optional && missing(value)) return null
  if (missing(value) || !Number.isSafeInteger(Number(value)) || Number(value) < 0) throw Error(label + '应为非负整数')
  return Number(value)
}
function vehicleBody() {
  const v = vehicle.value
  if (!v.plate.trim() || !v.keeper_id && (!original.id || original.keeper_id != null)) throw Error('请填写完整车牌并选择责任人')
  const body = { ...v, plate: v.plate.toUpperCase(), odometer: integer(v.odometer, '当前里程', original.odometer == null),
    remind_days: integer(v.remind_days, '提前天数'), remind_km: integer(v.remind_km, '提前公里数'),
    next_service_km: integer(v.next_service_km, '下次保养里程', true),
    insurance_due: v.insurance_due || null, inspection_due: v.inspection_due || null, service_due: v.service_due || null }
  if (original.id) body.expected_revision = original.revision
  if (mode === 'toggle') body.active = !original.active
  return body
}
function eventBody() {
  const e = event.value
  if (!e.vehicle_id || !e.occurred_on) throw Error('请选择车辆并填写记录日期')
  if (e.kind === 'fuel' && !(Number(e.liters) > 0)) throw Error('请填写大于零的实加油量')
  if (e.kind !== 'mileage' && e.kind !== 'service' && !(Number(e.amount) > 0)) throw Error('请填写大于零的实际金额')
  if (e.kind !== 'mileage' && (missing(e.amount) || Number(e.amount) < 0)) throw Error('请填写有效的费用金额')
  const body = {
    kind: e.kind, occurred_on: e.occurred_on, odometer: integer(e.odometer,'里程表读数',e.kind !== 'mileage'),
    amount: e.kind === 'mileage' ? 0 : e.amount, note: e.note, category: e.category || kinds[e.kind],
  }
  if (e.kind === 'fuel') Object.assign(body, { liters: e.liters, station: e.station, fuel_type: e.fuel_type })
  if (e.kind === 'service' && !existing) {
    if (e.service_due) body.service_due = e.service_due
    if (!missing(e.next_service_km)) body.next_service_km = integer(e.next_service_km,'下次保养里程')
  }
  if (e.source_sp_no) body.source_sp_no = e.source_sp_no
  if (existing) body.expected_revision = existing.revision
  else {
    const key = JSON.stringify([e.vehicle_id,body])
    if (idempotency?.key !== key) idempotency = { key, id: eventRequestId() }
    body.request_id = idempotency.id
  }
  return body
}
async function save() {
  if (busy.value || !allowed.value || conflict.value || possibleDuplicate.value && !separate.value) return
  busy.value = true
  error.value = ''
  const root = '/hr/vehicles', options = { silent: true }
  try {
    let result
    if (mode === 'match') {
      if (matchedId.value == null) throw Error('请选择车辆')
      result = await api.put(root + '/approvals/' + encodeURIComponent(approval.sp_no),
        { vehicle_id: matchedId.value || null, expected_revision: approval.revision }, options)
    } else if (mode === 'event') {
      const body = eventBody()
      result = existing ? await api.put(root + '/events/' + existing.id, body, options)
        : await api.post(root + '/' + event.value.vehicle_id + '/events', body, options)
    } else {
      const body = vehicleBody()
      result = original.id ? await api.put(root + '/' + original.id, body, options)
        : await api.post(root, body, options)
    }
    emit('saved', result)
  } catch (e) {
    error.value = e.message || '保存失败，请核对后重试。'
    conflict.value = e.code === 40901
  } finally { busy.value = false }
}
</script>

<style scoped>
:global(.vehicle-editor.el-dialog) { max-height: 93dvh; display: flex; flex-direction: column; overflow: hidden; border-radius: 14px; }
:global(.vehicle-editor .el-dialog__body) { overflow: auto; }
.editor { font-size: 13px; line-height: 1.6; color: var(--jc-ink-2); overflow-wrap: anywhere; padding: 0 3px; }
.fields { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 13px; }
.fields > *, .field { display: grid; align-content: start; gap: 5px; min-width: 0; }
.field { margin-top: 15px; }
h4 { font-size: 14px; margin: 20px 0 10px; }
.wide { grid-column: 1/-1; }
input:not([type=checkbox]), textarea { appearance: none; width: 100%; min-width: 0; min-height: 35px; padding: 5px 10px; border: 1px solid #d7dce5; border-radius: 7px; font-size: 14px; background: white; color: var(--jc-ink); }
input:disabled { opacity: .7; }
input:focus, textarea:focus { outline: 2px solid #7d9cce; }
.quick { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin: 5px 0 0; }
.quick button { padding: 7px 12px; font-size: 13px; color: var(--jc-ink-2); border: 1px solid #dfe3eb; border-radius: 8px; background: #fff; cursor: pointer; }
.quick button[aria-pressed=true] { color: var(--jc-brand); background: #eff3fb; border-color: #a3b7df; }
.quick button:disabled:not([aria-pressed=true]) { opacity: .5; cursor: not-allowed; }
p { margin: 6px 0; }
.summary, .warn, .error, .duplicate { margin: 10px 0 0; padding: 10px 12px; background: #f0f5fd; color: #254b7c; border-radius: 8px; }
.warn, .duplicate { background: #fff6e6; color: #8b5c18; }
.error { color: var(--jc-down); background: var(--jc-down-bg); }
.duplicate { display: flex; align-items: flex-start; gap: 7px; cursor: pointer; }
.muted, small { color: #697485; }
@media(max-width: 530px) {
  .fields { grid-template-columns: minmax(0,1fr); }
  .quick button { padding: 8px; }
  input:not([type=checkbox]), textarea { min-height: 39px; font-size: 16px; }
}
</style>
