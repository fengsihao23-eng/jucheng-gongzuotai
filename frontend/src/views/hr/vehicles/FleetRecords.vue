<template>
  <section class="jc-card ledger" data-audit-private>
    <div class="head">
      <div>
        <h3>{{ approvals ? '用车与费用审批' : '费用与里程实录' }}</h3>
        <p v-if="approvals">用车 {{ data.totals.use_count }} 笔 · 已通过 {{ data.totals.approved_uses }} 笔 · 已批 {{ km(data.totals.approved_km) }} · 待关联用车 {{ unknownUses }} 笔、费用 {{ unmatchedCount - unknownUses }} 笔</p>
        <p v-else>审批有金额时按审批日计费，补录实加升数和里程不会重复计费。未关联的实录按发生日期计费。</p>
      </div>
      <el-input v-model="query" aria-label="查找明细" :placeholder="approvals ? '车牌、尾号、申请人、审批单号' : '车牌、油站、经办人、审批单号'" clearable />
    </div>
    <div class="tabs" role="group" aria-label="明细类型">
      <button v-for="item in options" type="button" :key="item.key" :aria-pressed="filter === item.key" @click="filter = item.key">{{ item.title }} <small>{{ item.count }}</small></button>
      <el-select v-if="approvals" v-model="status" aria-label="审批状态" placeholder="全部状态" clearable>
        <el-option v-for="name in statuses" :key="name" :label="name" :value="name" />
      </el-select>
    </div>
    <div v-if="!filtered.length" class="blank">当前范围内没有匹配的{{ approvals ? '审批' : '车辆记录' }}。</div>
    <div v-else class="records">
      <article v-for="r in display" :key="r.sp_no || r.id">
        <div class="primary">
          <b>{{ approvals ? r.vehicle_plate || (r.match === 'shared' ? '不指定单车' : '车辆待关联') : r.plate }}</b>
          <small>{{ r.occurred_on }}</small>
          <span v-if="approvals">原车牌 {{ r.plate || '未填写' }}</span>
        </div>
        <div class="describe">
          <b>{{ approvals ? approvalKinds[r.kind] : kinds[r.kind] }}</b>
          <span v-if="r.category && r.category !== (approvals ? approvalKinds[r.kind] : kinds[r.kind])"> · {{ r.category }}</span>
          <p v-if="approvals">{{ [r.template, r.sp_no].filter(Boolean).join(' · ') }}</p>
          <p v-else>{{ [r.fuel_type,r.station,r.source_sp_no ? '关联 ' + r.source_sp_no : '手工登记'].filter(Boolean).join(' · ') }}</p>
          <p v-if="r.note">{{ r.note }}</p>
        </div>
        <div>
          <strong v-if="r.kind === 'use'">{{ km(r.distance_km) }}</strong>
          <strong v-else-if="r.kind === 'mileage'">{{ km(r.odometer) }}</strong>
          <strong v-else>{{ r.amount == null ? '未填金额' : money(r.amount) }}</strong>
          <p v-if="r.kind === 'use'">{{ [r.start_on, r.end_on].filter(Boolean).join(' 至 ') }}</p>
          <p v-if="!approvals && r.kind === 'fuel'">{{ count(r.liters) }} 升</p>
          <p v-if="r.kind !== 'mileage' && r.odometer != null">里程 {{ km(r.odometer) }}</p>
        </div>
        <div>
          <template v-if="approvals">
            <StatusPill :text="r.status_name" :tone="approved(r) ? 'up' : r.status === 1 ? 'warn' : ''" />
            <p>申请人 {{ r.applicant_name || '—' }}</p>
            <p v-if="r.operator">使用人 {{ r.operator }}</p>
          </template>
          <template v-else>
            <StatusPill v-if="r.kind !== 'mileage'" :text="r.counted ? '实录计费' : r.source_status === 2 ? '已由审批计费' : '未计费'" :tone="r.counted ? 'up' : 'info'" />
            <p>经办人 {{ r.operator || '—' }}</p>
          </template>
        </div>
        <div v-if="approvals" class="row-actions">
          <small>{{ r.event_id ? '已关联实录 #' + r.event_id : matches[r.match] }}</small>
          <el-button v-if="canMatch && grouped?.has(r.sp_no)" link type="primary" @click="emit('review',r.sp_no)">按组核对</el-button>
          <el-button v-if="canMatch && !r.event_id" link type="primary" @click="emit('action', {mode:'match', approval:r})">{{ unmatched(r) ? '关联车辆' : '更改关联' }}</el-button>
          <el-button v-if="write && approved(r) && r.kind !== 'use' && !r.event_id && active.has(r.vehicle_id)"
            plain type="primary" size="small" @click="addRecord(r)">{{ fuelApproval(r) ? '补充实加记录' : '补充费用记录' }}</el-button>
        </div>
        <div v-else-if="write" class="row-actions">
          <el-button link type="primary" @click="emit('action',{mode:'event',event:r})">编辑记录</el-button>
        </div>
      </article>
    </div>
    <el-pagination v-if="filtered.length > 20" v-model:current-page="page" :page-size="20" :total="filtered.length" :pager-count="5" size="small" layout="prev, pager, next" />
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { money } from '@/utils/format'
import { approvalKinds, approved, count, fuelApproval, kinds, km, unmatched } from './fleet'

const props = defineProps({ approvals:Boolean, write:Boolean, canMatch:Boolean, grouped:Set, data:Object, initial:String })
const emit = defineEmits(['action','review'])
const query = ref(''), page = ref(1), filter = ref(props.initial || 'all'), status = ref('')
const rows = computed(() => props.approvals ? props.data.approvals : props.data.events)
const active = computed(() => new Set(props.data.vehicles.filter(v => v.active).map(v => v.id)))
const matches = { manual:'人工关联', auto:'自动匹配', unmatched:'待关联', shared:'保留为共用' }
const unmatchedCount = computed(() => rows.value.filter(unmatched).length)
const unknownUses = computed(() => rows.value.filter(a => a.kind === 'use' && unmatched(a)).length)
const statuses = computed(() => [...new Set(rows.value.map(r => r.status_name).filter(Boolean))])
const options = computed(() => {
  const types = [{ key:'all', title:'全部',count:rows.value.length }]
  if (props.approvals) {
    types.push({ key:'unmatched',title:'待关联',count:unmatchedCount.value })
    const shared = rows.value.filter(r => r.match === 'shared').length
    if (shared) types.push({ key:'shared', title:'共用', count:shared })
  }
  for (const [key,title] of Object.entries(props.approvals ? approvalKinds : kinds)) types.push({key,title,count:rows.value.filter(r => r.kind === key).length})
  return types
})
const filtered = computed(() => {
  const q = query.value.trim().toLowerCase()
  return rows.value.filter(r => {
    if (status.value && r.status_name !== status.value) return false
    if (filter.value === 'unmatched' && !unmatched(r)) return false
    if (filter.value === 'shared' && r.match !== 'shared') return false
    if (!['all', 'shared', 'unmatched'].includes(filter.value) && filter.value !== r.kind) return false
    return !q || [r.plate, r.vehicle_plate, r.sp_no, r.source_sp_no, r.note, r.station, r.category, r.applicant_name, r.operator].some(v => String(v || '').toLowerCase().includes(q))
  })
})
const display = computed(() => filtered.value.slice((page.value-1)*20, page.value*20))
watch([filter, query, status, rows], () => { page.value = 1 })
watch(() => props.initial, val => { filter.value = val; query.value = ''; status.value = '' })
function addRecord(approval) {
  const kind = fuelApproval(approval) ? 'fuel' : /保养/.test(approval.category) ? 'service' : /维修/.test(approval.category) ? 'repair' : 'other'
  emit('action', {mode:'event', approval, kind})
}
</script>

<style scoped>
.ledger { container-type: inline-size; min-width:0; }
.head, .tabs { display:flex; flex-wrap:wrap; align-items:center; gap:10px; padding:16px 18px 0; }
.head { justify-content:space-between; }
.head .el-input { width:min(270px,100%); }
h3 { margin:0; font-size:16px; }
p, small { display:block; color:#677387; line-height:1.55; font-size:12px; margin:4px 0 0; }
.tabs { padding-bottom:14px; gap:5px; }
.tabs .el-select { margin-left:auto; width:130px; }
.tabs button { display:inline-flex; align-items:center; gap:5px; cursor:pointer; background:none; border:none; color:#515b6d; border-radius:7px; font:inherit; font-size:13px; padding:7px 11px; }
.tabs small { margin:0; }
.tabs button[aria-pressed=true], .tabs button:hover { color:var(--jc-brand); background:var(--jc-brand-50); }
article { border-top:1px solid var(--jc-line-2); padding:17px 18px; display:grid; gap:14px; align-items:start; grid-template-columns:1fr 1.8fr 1.15fr 1.1fr minmax(116px,1fr); font-size:13px; line-height:1.6; overflow-wrap:anywhere; }
.primary span { color:#596475; font-size:12px; }
.primary b { letter-spacing:.02em; color:#29487e; font-size:14px; }
strong { font-size:15px; font-weight:600; }
.row-actions { display:grid; justify-items:end; gap:5px; }
.row-actions .el-button { margin:0; }
.blank { padding:45px 12px; text-align:center; color:var(--jc-ink-3); }
.el-pagination { padding:14px; justify-content:center; }
@container (max-width:760px) {
  article { grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; padding:14px; }
  .describe { grid-column:1/-1; grid-row:2; }
  .primary { grid-column:1/-1; }
  .primary b, .primary small, .primary span { display:inline; margin-right:8px; }
  .row-actions { grid-column:1/-1; display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .row-actions .el-button { min-height:30px; }
  .tabs .el-select { margin-left:0; }
  .tabs, .head { padding-inline:12px; }
  .tabs button { padding:7px; min-height:36px; }
}
</style>
