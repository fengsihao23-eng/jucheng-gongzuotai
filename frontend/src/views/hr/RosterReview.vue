<template>
  <article v-if="allowed && plan" class="roster-review" aria-label="员工档案确认单">
    <header>
      <strong>员工档案</strong>
      <span :class="{ success: state === 'executed' }">{{ labels[state] || '暂不可用' }}</span>
    </header>
    <section v-if="state === 'pending'">
      <div class="stats">
        <b>新增 {{ plan.create_count || 0 }}</b><b>更新 {{ plan.update_count || 0 }}</b>
        <span>不变 {{ plan.unchanged_count || 0 }}</span>
        <button v-if="invalid" class="problem" type="button" @click="jump">待修正 {{ invalid }}</button>
      </div>
      <p class="muted">只补录人事信息。留空不修改已有值，账号、部门与权限保持不变。</p>
      <p v-if="plan.skipped_fields?.length" class="muted">已忽略 {{ plan.skipped_fields.join('、') }}</p>
      <p v-for="(item,i) in plan.warnings" :key="'w'+i" class="warn">{{ item }}</p>
      <p v-for="(item,i) in plan.errors" :key="'e'+i" class="problem">{{ item }}</p>
      <div v-for="(row, offset) in visibleRows" :key="plan.id + ':' + (start + offset)" class="entry">
        <div class="row-head">
          <span class="op" :class="row.action">{{ actions[row.action] || '待核对' }}</span>
          <b>{{ row.matched_name || row.name || '未提供姓名' }}</b>
          <small>{{ row.matched_userid || row.userid || row.employee_no }}</small>
          <el-button link type="primary" :disabled="busy || disabled || editing !== null" @click="edit(start + offset)">修改</el-button>
          <el-button v-if="rows.length > 1" link type="danger" :disabled="busy || disabled || editing !== null" @click="remove(start + offset)">移除本行</el-button>
        </div>
        <small v-if="row.sheet || row.row" class="origin">{{ row.sheet }} {{ row.row ? '第 ' + row.row + ' 行' : '' }}</small>
        <p v-for="(msg,i) in row.warnings" :key="'w'+i" class="warn">{{ msg }}</p>
        <p v-for="(msg,i) in row.errors" :key="'e'+i" class="problem">{{ msg }}</p>
        <template v-if="editing === start + offset">
          <RosterFields v-model="draft" :disabled="busy" />
          <div class="controls">
            <el-button size="small" :disabled="busy" @click="discard">放弃修改</el-button>
            <el-button size="small" type="primary" :loading="busy" @click="revise">重新核对</el-button>
          </div>
        </template>
        <div v-else v-for="change in row.changes || []" :key="change.field" class="diff">
          <span>{{ change.label || change.field }}</span>
          <div><template v-if="change.before != null && change.before !== ''"><del>{{ change.before }}</del> → </template><strong>{{ change.after ?? '—' }}</strong></div>
        </div>
      </div>
      <nav v-if="rows.length > size" class="controls">
        <el-button size="small" :disabled="!start || editing !== null" @click="start -= size">上一页</el-button>
        <small>{{ start + 1 }}–{{ Math.min(rows.length, start + size) }} / {{ rows.length }}</small>
        <el-button size="small" :disabled="start + size >= rows.length || editing !== null" @click="start += size">下一页</el-button>
      </nav>
      <footer>
        <small v-if="editing !== null">请先重新核对修改，再确认写入。</small>
        <small v-else-if="invalid || plan.errors?.length">请先修正错误，整单尚未写入。</small>
        <small v-else-if="!hasChanges">没有需要写入的变更。</small>
        <small v-else>确认前不会写入{{ expiry ? ' · ' + expiry + ' 前有效' : '' }}</small>
        <p v-if="error" role="alert" class="problem">{{ error }}</p>
        <div class="controls">
          <el-button :disabled="busy || disabled" @click="decide(false)">取消</el-button>
          <el-button v-if="conflict" :loading="busy" @click="refresh">读取最新清单</el-button>
          <el-button v-else type="primary" :disabled="!ready" :loading="busy" @click="decide(true)">确认写入</el-button>
        </div>
      </footer>
    </section>
    <section v-else class="receipt" role="status">
      <template v-if="state === 'executed'">{{ plan.result?.message || '已写入员工档案。' }}
        <span v-if="plan.result?.create_count != null">新增 {{ plan.result.create_count }} · 更新 {{ plan.result.update_count || 0 }}</span>
      </template>
      <span v-else-if="state === 'expired'">清单已过期，请重新提交资料核对。</span>
      <span v-else-if="state === 'cancelled'">本次未写入员工档案。</span>
    </section>
  </article>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'
import { canRoster, rosterInput } from './roster'
import RosterFields from './RosterFields.vue'

const props = defineProps({ initial: { type: Object, required: true }, disabled: Boolean })
const emit = defineEmits(['updated', 'decided'])
const auth = useAuth()
const owner = auth.profile?.id
const allowed = computed(() => owner === auth.profile?.id && canRoster(auth))
const plan = ref(null), draft = ref({}), editing = ref(null)
const start = ref(0), busy = ref(false), error = ref(''), conflict = ref(false)
const size = 5
const actions = { create: '新增', update: '更新', unchanged: '不变', error: '待修正' }
const labels = { pending: '等待核对', executed: '已完成', cancelled: '已取消', expired: '已过期' }
const state = computed(() => plan.value?.state || 'pending')
const rows = computed(() => plan.value?.rows || [])
const visibleRows = computed(() => rows.value.slice(start.value, start.value + size))
const expiry = computed(() => plan.value?.expires_at ? new Date(plan.value.expires_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '')
const invalid = computed(() => plan.value?.error_count || rows.value.filter(r => r.action === 'error' || r.errors?.length).length)
const hasChanges = computed(() => plan.value?.create_count > 0 || plan.value?.update_count > 0)
const ready = computed(() => allowed.value && !props.disabled && state.value === 'pending' && !busy.value &&
  editing.value === null && !invalid.value && !plan.value?.errors?.length && hasChanges.value && rows.value.length && !conflict.value)
function jump() {
  if (editing.value !== null) return
  const i = rows.value.findIndex(row => row.action === 'error' || row.errors?.length)
  if (i >= 0) start.value = Math.floor(i / size) * size
}
function discard() { editing.value = null; draft.value = {} }
function edit(i) { editing.value = i; draft.value = rosterInput(rows.value[i]) }
let timer, generation = 0
function reset() { clearTimeout(timer); generation++; discard(); plan.value = null; error.value = ''; busy.value = conflict.value = false }
function show(next) {
  reset()
  if (!allowed.value || !next) return
  plan.value = next
  if (state.value !== 'pending') return
  if (start.value >= rows.value.length) start.value = 0
  if (!next.expires_at) return
  const remaining = next.expires_at * 1000 - Date.now()
  const expire = () => {
    discard()
    plan.value = { id: next.id, state: 'expired' }
    if (!busy.value) emit('updated', plan.value)
  }
  if (remaining <= 0) expire()
  else timer = setTimeout(expire, Math.min(remaining, 2147483647))
}
watch([allowed, () => props.initial], ([, value]) => show(value), { immediate: true })
onBeforeUnmount(reset)
async function submit(method, payload) {
  if (!allowed.value || busy.value || state.value !== 'pending') return
  const id = plan.value.id, current = generation
  const url = '/hr/roster/' + encodeURIComponent(id)
  busy.value = true
  error.value = ''
  try {
    const result = method ? await api.post(url + '/' + method, { revision: plan.value.revision, ...payload }, { silent: true })
      : await api.get(url, null, { silent: true })
    if (current !== generation || !allowed.value) return
    const next = { id, ...result }
    show(next)
    emit('updated', next)
    if (['executed', 'cancelled', 'expired'].includes(next.state)) {
      if (next.state === 'executed') announceBusinessChange()
      emit('decided', next)
    }
  } catch (e) {
    if (current !== generation) return
    if ([40301, 40401].includes(e.code)) {
      show({ id, state: 'expired' })
      emit('updated', plan.value)
      return
    }
    conflict.value = e.code === 40901 || !method
    error.value = e.message || '未能完成核对，请重试。'
  } finally { if (current === generation) busy.value = false }
}
function remove(index) {
  if (editing.value !== null || rows.value.length < 2) return
  return submit('revise', { rows: rows.value.filter((_, i) => i !== index).map(rosterInput) })
}
function revise() {
  if (editing.value == null) return
  const next = rows.value.map((row, i) => rosterInput(i === editing.value ? draft.value : row))
  return submit('revise', { rows: next })
}
function refresh() { return submit('') }
function decide(approve) { if (!approve || ready.value) return submit('confirm', { approve }) }
</script>

<style scoped>
.roster-review { margin-top: 14px; min-width: 0; overflow: hidden; border: 1px solid #d8e1ef; border-radius: 14px; color: #27334b; background: #fff; font-size: 13px; line-height: 1.6; overflow-wrap: anywhere; }
header, .stats, .controls, .row-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
header { padding: 12px 16px; justify-content: space-between; background: #f2f6fc; color: var(--jc-brand); }
header strong { font-size: 15px; }
header span, .op { font-size: 12px; }
.success { color: var(--jc-up); }
section { padding: 14px 16px; }
.stats { gap: 6px 16px; }
p { margin: 6px 0; }
.muted, small, del { color: #667388; font-size: 12px; }
.problem { color: #ab3f34; }
button.problem { background: transparent; cursor: pointer; border: none; padding: 0; text-decoration: underline; }
.warn { color: #975c11; }
.entry { border-top: 1px solid #ebeff4; padding: 12px 0 8px; }
.op { padding: 2px 7px; border-radius: 5px; background: #edf1f6; }
.op.create { color: #23705d; background: #e9f7f0; }
.op.update { color: #24549e; background: #edf3fd; }
.op.error { color: #a33a2d; background: #fdf0ec; }
.row-head .el-button { margin-left: auto; }
.row-head .el-button + .el-button { margin-left: 4px; }
.origin { display: block; margin: 3px 0 6px; }
.diff { display: grid; grid-template-columns: minmax(65px, 26%) 1fr; gap: 8px; margin: 3px 0; }
.diff span { color: #627086; }
.diff strong { font-weight: 550; }
footer { border-top: 1px solid #ebeff4; padding-top: 10px; margin-top: 6px; }
.controls { justify-content: flex-end; margin-top: 8px; }
.controls .el-button { margin: 0; }
nav.controls { justify-content: center; }
.receipt span { margin-left: 4px; }
</style>
