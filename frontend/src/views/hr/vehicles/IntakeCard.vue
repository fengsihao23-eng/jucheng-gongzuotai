<template>
  <section class="review" data-audit-private>
    <div class="body">
      <header>
        <div class="summary-line">
          <StatusPill :text="labels[group.kind] || '待核对'" :tone="profile ? 'brand' : 'warn'" />
          <strong>{{ profile ? target?.plate : group.plate || '未识别完整车牌' }}</strong>
          <small>{{ group.source_count ?? sources.length }} 笔来源审批</small>
        </div>
        <p>{{ group.reason }}</p>
        <p v-if="profile && group.missing?.length">待补充 {{ group.missing.join('、') }}</p>
      </header>

      <details v-if="sources.length" :open="!profile" class="sources">
        <summary>{{ profile ? '查看建档依据' : '核对要关联的审批' }} · {{ profile ? sources.length + ' 笔' : '已选 ' + checked.length + ' / ' + sources.length }}</summary>
        <div v-if="!profile" class="bulk">
          <span>{{ shared ? '只勾选不指定单车的审批。' : '只勾选确属同一辆车的审批。' }}</span>
          <button type="button" :disabled="disabled || !filtered.length" @click="toggleAll">{{ allSelected ? '取消全选' : query ? '选中筛选结果' : '全选本组' }}</button>
        </div>
        <el-input v-if="sources.length > 5" clearable v-model="query" aria-label="筛选本组审批" placeholder="搜索日期、申请人、用途或单号" />
        <p v-if="!filtered.length" class="muted">没有符合条件的审批。</p>
        <div class="scroll">
          <label v-for="row in filtered" :key="row.sp_no" :class="{ selectable: !profile }">
            <input v-if="!profile" v-model="checked" :value="row.sp_no" type="checkbox" :aria-label="'关联审批 ' + row.sp_no" :disabled="disabled || (checked.length >= 200 && !checked.includes(row.sp_no))" />
            <span>
              <b>{{ row.category || approvalKinds[row.kind] }} · {{ row.plate || '未填车牌' }}</b>
              <small>{{ [row.occurred_on, row.applicant_name, row.operator, row.sp_no].filter(Boolean).join(' · ') }}</small>
              <small v-if="row.note">{{ row.note }}</small>
            </span>
            <span class="source-stat">
              {{ row.status_name }}
              <small v-if="row.odometer != null">里程 {{ km(row.odometer) }}</small>
              <small v-if="row.amount != null">{{ money(row.amount) }}</small>
            </span>
          </label>
        </div>
      </details>

      <template v-if="!profile">
        <h4>确认归属</h4>
        <div class="choices" role="group" aria-label="关联方式">
          <button type="button" :aria-pressed="!create && !shared" :disabled="disabled || !vehicles.length" @click="shared = false; create = false">选择已有车辆</button>
          <button type="button" :aria-pressed="create && !shared" :disabled="disabled" @click="shared = false; create = true">补全车牌并建档</button>
          <button type="button" :aria-pressed="shared" :disabled="disabled" @click="shared = true">不指定单车</button>
        </div>
        <p v-if="shared" class="shared-note">勾选的审批会移出待核对列表，保留原审批和金额，不计入任何单车。后续可在审批明细中更改关联。</p>
        <template v-else-if="!create">
          <div v-if="candidates.length" class="candidates">
            <button v-for="v in candidates" :key="v.id" type="button" :disabled="disabled" :aria-pressed="vehicleId === v.id" @click="vehicleId = v.id">
              <b>{{ v.plate }}</b><small>{{ vehicleDesc(v) }}</small>
            </button>
          </div>
          <el-select v-model="vehicleId" filterable clearable aria-label="目标车辆" placeholder="搜索车牌、责任人或车型" :disabled="disabled">
            <el-option v-for="v in vehicles" :key="v.id" :value="v.id" :label="v.plate + ' · ' + vehicleDesc(v)" />
          </el-select>
        </template>
      </template>

      <template v-if="!shared && (profile || create || target)">
        <h4 v-if="inputs.length">{{ create ? '填写车辆档案' : '补充缺失资料' }} <small>可先填已核实的内容，留空不写入</small></h4>
        <div class="fields">
          <div v-for="f in inputs" :key="f.key">
            <span>{{ f.label }}</span>
            <el-select v-if="f.key === 'keeper_id'" v-model="fields.keeper_id" filterable clearable :disabled="disabled"
              placeholder="搜索姓名或部门" aria-label="责任人">
              <el-option v-for="k in data.keepers" :key="k.id" :label="keeperLabel(k)" :value="k.id" />
            </el-select>
            <input v-else v-model="fields[f.key]" :aria-label="f.label" :type="f.type || 'text'" :min="f.min"
              :step="f.type === 'number' ? 1 : undefined" :disabled="disabled" :placeholder="f.placeholder" :maxlength="f.key === 'plate' ? 24 : 100" />
            <button v-if="suggestion(f)" class="suggestion" type="button" :disabled="disabled" @click="fields[f.key] = group.suggestions[f.key]">
              采用建议 · {{ suggestion(f) }}
            </button>
          </div>
        </div>
        <p v-if="keeper?.can_receive_alerts === false" class="warning">该责任人暂无车辆权限，只能在模块内查看提醒。请核对是否需要调整责任人。</p>
        <p v-else-if="inputs.some(i => i.key === 'keeper_id') && !keeper" class="muted">未指定责任人时，无法发送个人到期提醒。</p>
        <p v-if="duplicate" class="warning">该车牌已有档案，请选择已有车辆。</p>
      </template>
    </div>
    <footer>
      <p v-if="issue || localError" role="alert">{{ issue || localError }}</p>
      <small v-else-if="!profile">{{ checked.length ? '仅处理勾选的 ' + checked.length + ' 笔审批' : '请勾选要关联的审批' }}</small>
      <div>
        <el-button :disabled="saving" @click="emit('close')">稍后处理</el-button>
        <el-button v-if="conflict" :disabled="disabled" @click="emit('refresh')">刷新清单</el-button>
        <el-button v-else type="primary" :disabled="!canSubmit" :loading="saving" @click="submit">
          {{ shared ? '确认不指定单车' : profile ? '确认补充' : create ? '建档并关联' : '确认关联' }}
        </el-button>
      </div>
    </footer>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { money } from '@/utils/format'
import { approvalKinds, km, missing } from './fleet'

const props = defineProps({ group:Object, data:Object, disabled:Boolean, saving:Boolean, conflict:Boolean, issue:String })
const emit = defineEmits(['submit', 'refresh', 'close'])
const labels = { profile:'档案待补充', plate:'完整车牌', suffix:'尾号待核对', conflict:'车牌有冲突', unknown:'车牌待确认' }
const definitions = [
  {key:'plate',label:'完整车牌号',placeholder:'请填写完整车牌'},
  {key:'keeper_id',label:'责任人'},
  {key:'odometer',label:'当前里程（公里）',type:'number',min:0,placeholder:'请核对仪表读数'},
  {key:'model',label:'品牌及车型'},
  {key:'insurance_due',label:'保险到期日',type:'date'},
  {key:'inspection_due',label:'年检到期日',type:'date'},
  {key:'service_due',label:'下次保养日期',type:'date'},
  {key:'next_service_km',label:'下次保养里程（公里）',type:'number',min:1},
]
const profile = props.group.kind === 'profile'
const shared = ref(false), query = ref('')
const sources = computed(() => props.group.sources || [])
const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return sources.value
  return sources.value.filter(r => [r.plate,r.category,r.template,r.sp_no,r.occurred_on,r.applicant_name,r.operator,r.note].some(v => String(v || '').toLowerCase().includes(q)))
})
const vehicles = computed(() => props.data.vehicles || [])
const candidates = computed(() => vehicles.value.filter(v => props.group.candidate_ids?.includes(v.id)))
const create = ref(!profile && (!vehicles.value.length || (props.group.kind === 'plate' && !candidates.value.length)))
const vehicleId = ref(profile ? props.group.vehicle_id : null)
const checked = ref(props.group.kind === 'plate' && sources.value.length <= 200 ? sources.value.map(s => s.sp_no) : [])
const allSelected = computed(() => filtered.value.length && filtered.value.every(row => checked.value.includes(row.sp_no)))
const target = computed(() => create.value ? null : vehicles.value.find(v => v.id === vehicleId.value))
const inputs = computed(() => definitions.filter(f => create.value || (target.value && f.key !== 'plate' && missing(target.value[f.key]))))
const keeperLabel = k => [k.name,k.dept_name].filter(Boolean).join(' · ')
const vehicleDesc = v => [v.keeper_name || '责任人待确认', v.model, !v.active && '已停用'].filter(Boolean).join(' · ')
const normalize = plate => String(plate || '').normalize('NFKC').toUpperCase().replace(/[\s.·•-]/g, '')
const fields = ref({}), localError = ref('')
const keeper = computed(() => props.data.keepers?.find(k => k.id === fields.value.keeper_id))
const duplicate = computed(() => create.value && normalize(fields.value.plate) && vehicles.value.some(v => normalize(v.plate) === normalize(fields.value.plate)))
const filled = value => !missing(value) && String(value).trim() !== ''
const canSubmit = computed(() => {
  if (props.disabled || props.conflict) return false
  if (shared.value) return checked.value.length > 0
  if (duplicate.value || (!create.value && !target.value)) return false
  if (profile) return inputs.value.some(f => filled(fields.value[f.key]))
  return checked.value.length > 0 && (!create.value || filled(fields.value.plate))
})
watch(shared, () => { localError.value = '' })
watch([vehicleId,create], () => {
  fields.value = create.value && props.group.kind === 'plate' ? { plate:props.group.plate || '' } : {}
  localError.value = ''
}, { immediate:true })
function suggestion(f) {
  const value = props.group.suggestions?.[f.key]
  if (!filled(value) || fields.value[f.key] === value) return ''
  if (f.key !== 'keeper_id') return String(value)
  const candidate = props.data.keepers?.find(k => k.id === value)
  return candidate ? keeperLabel(candidate) : ''
}
function toggleAll() {
  const picked = new Set(checked.value), remove = allSelected.value
  for (const row of filtered.value) remove ? picked.delete(row.sp_no) : picked.add(row.sp_no)
  checked.value = [...picked].slice(0, 200)
  localError.value = picked.size > 200 ? '每次最多选择 200 笔，已保留前 200 笔。' : ''
}
function submit() {
  if (!canSubmit.value) return
  if (shared.value) return emit('submit', { vehicle_id:null, fields:{}, source_numbers:[...checked.value], keep_unassigned:true })
  const values = {}
  for (const field of inputs.value) {
    const raw = fields.value[field.key]
    if (!filled(raw)) continue
    if (field.type === 'number' && (!Number.isSafeInteger(+raw) || +raw < field.min || +raw > 9999999)) {
      localError.value = field.label + '须为 ' + field.min + ' 至 9,999,999 的整数。'
      return
    }
    values[field.key] = field.key === 'plate' ? normalize(raw) : typeof raw === 'string' ? raw.trim() : raw
  }
  if (create.value && !values.plate) { localError.value = '请补全车牌号。'; return }
  emit('submit', {
    vehicle_id:create.value ? null : vehicleId.value, fields:values,
    source_numbers:profile ? [] : [...checked.value],
  })
}
</script>

<style scoped>
.review { display:flex; flex-direction:column; min-height:0; line-height:1.65; color:#2a384d; overflow-wrap:anywhere; font-size:13px; }
.body { min-height:0; overflow:auto; overscroll-behavior:contain; padding:12px 3px; }
.summary-line,.bulk,footer,footer > div,.choices { display:flex; align-items:center; flex-wrap:wrap; gap:8px; }
header { padding:13px 15px; background:#f3f6fb; border:1px solid #e2e8f3; border-radius:10px; }
.summary-line strong { font-size:17px; color:#233f7b; }
.summary-line small { margin-left:auto; }
p { margin:6px 0 0; }
small,.muted { font-size:12px; color:#64748a; }
small { display:block; }
.warning { color:#995911; }
.shared-note { padding:10px 12px; border-radius:8px; background:#fff6e7; color:#825315; }
.sources .el-input { padding:7px; }
.sources > p { padding-left:11px; }
.body { scroll-padding-bottom:12px; }
.sources { margin-top:14px; border:1px solid #dfe5ee; border-radius:10px; }
summary { cursor:pointer; padding:10px 13px; font-weight:550; }
.bulk { justify-content:space-between; padding:6px 13px; background:#f7f9fc; font-size:12px; }
:where(button:not(.el-button)) { font:inherit; cursor:pointer; color:var(--jc-brand); padding:0; background:transparent; border:none; }
button:disabled { cursor:default; opacity:.55; }
.scroll { max-height:215px; overflow:auto; }
.scroll label { display:flex; align-items:flex-start; gap:10px; padding:10px 13px; border-top:1px solid #eef1f6; }
.scroll label > span:first-of-type { min-width:0; flex:1; }
.selectable { cursor:pointer; }
.selectable:has(:checked) { background:#f4f8ff; }
input[type=checkbox] { accent-color:var(--jc-brand); flex:none; width:16px; height:16px; margin:3px 0; }
.source-stat { text-align:right; font-size:12px; max-width:35%; }
h4 { display:flex; flex-wrap:wrap; justify-content:space-between; margin:17px 0 8px; font-size:14px; }
h4 small { font-weight:400; }
.choices { margin-bottom:10px; }
.choices button, .candidates button { text-align:left; padding:8px 12px; border:1px solid #d8e0ed; border-radius:8px; }
button[aria-pressed=true] { background:#eef4ff; border-color:#587eba; }
.candidates,.fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:11px; }
.candidates { margin-bottom:10px; }
.candidates b { font-size:15px; }
.fields > div { display:grid; min-width:0; gap:4px; align-content:start; }
.fields input { min-width:0; appearance:none; border:1px solid #d9e0ea; border-radius:7px; height:34px; padding:6px 10px; font:inherit; color:#242f43; background:#fff; width:100%; }
.fields input:focus { outline:2px solid #7d9cce; }
.suggestion { justify-self:start; color:#2656a2; font-size:12px; }
footer { border-top:1px solid #e3e8f1; padding-top:12px; }
footer p { color:var(--jc-down); flex:1 1 150px; margin:0; }
footer > div { margin-left:auto; }
footer .el-button { margin:0; }
@media(max-width:530px) {
  .fields,.candidates { grid-template-columns:minmax(0,1fr); gap:9px; }
  .fields input, .choices button, footer .el-button { min-height:38px; }
  .fields input { font-size:16px; }
  .summary-line small { margin-left:0; }
  .choices button { padding:7px 9px; }
  .scroll label { display:grid; grid-template-columns:auto minmax(0,1fr); gap:4px 7px; padding:9px 8px; }
  .scroll label:not(.selectable) { grid-template-columns:minmax(0,1fr); }
  .source-stat { grid-column:-2/-1; display:flex; gap:8px; flex-wrap:wrap; max-width:none; }
}
</style>
