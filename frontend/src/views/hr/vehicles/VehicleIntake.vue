<template>
  <section class="intake-strip" aria-label="审批自动整理" data-audit-private>
    <div class="marker"><el-icon><MagicStick /></el-icon></div>
    <div class="text">
      <strong>审批自动整理</strong>
      <span v-if="pending && !plan">正在核对车辆档案…</span>
      <span v-else-if="error" role="alert" class="error">{{ error }}</span>
      <span v-else-if="plan">自动建档 {{ plan.auto_total || 0 }} 辆 · 已关联 {{ plan.linked || 0 }} 笔<template v-if="plan.shared"> · 共用 {{ plan.shared }} 笔</template> · 全部日期</span>
      <small v-if="receipt" role="status">{{ receipt }}</small>
    </div>
    <div class="actions">
      <el-button v-if="error" :loading="pending" @click="load()">重新获取</el-button>
      <template v-else>
        <el-button :disabled="pending || disabled" :loading="running" @click="run">小聚整理</el-button>
        <el-button v-if="profileIds.size" :disabled="pending || disabled" type="primary" plain
          @click="open(groups.find(g => g.kind === 'profile'))">待补充 {{ profileIds.size }} 辆</el-button>
        <el-button v-if="groups.some(g => g.kind !== 'profile')" :disabled="pending || disabled" type="primary"
          @click="open(groups.find(g => g.kind !== 'profile'))">核对归属 {{ plan.unresolved }} 笔</el-button>
      </template>
    </div>
    <el-dialog v-if="chosen" :model-value="true" title="核对车辆档案" class="intake-dialog" append-to-body
      align-center width="min(780px, 96vw)" :close-on-click-modal="false" :show-close="!saving"
      :close-on-press-escape="!saving" @update:model-value="v => !v && later()">
      <div class="review-nav">
        <el-select :model-value="chosen.key" filterable :disabled="saving || pending" aria-label="切换核对组" @change="value => open(groups.find(g => g.key === value))">
          <el-option v-for="(group, i) in groups" :key="group.key" :value="group.key" :label="(i + 1) + '. ' + group.title" />
        </el-select>
        <div>
          <button type="button" aria-label="上一组" :disabled="saving || pending || index <= 0" @click="open(groups[index-1])"><el-icon><ArrowLeft /></el-icon></button>
          <span>{{ index + 1 }} / {{ groups.length }}</span>
          <button type="button" aria-label="下一组" :disabled="saving || pending || index >= groups.length-1" @click="open(groups[index+1])"><el-icon><ArrowRight /></el-icon></button>
        </div>
      </div>
      <div v-if="receipt" class="receipt" role="status">{{ receipt }}</div>
      <IntakeCard :key="chosen.key + ':' + chosen.version" :group="chosen" :data="data" :disabled="pending || saving || disabled"
        :saving="saving" :conflict="conflict" :issue="issue" @submit="confirm" @refresh="reload" @close="later" />
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ArrowRight, MagicStick } from '@element-plus/icons-vue'
import { useAuth } from '@/store/auth'
import api, { sessionChanged } from '@/api/client'
import IntakeCard from './IntakeCard.vue'

const props = defineProps({ data: Object, disabled: Boolean, vehicleId: Number })
const emit = defineEmits(['refresh','opened'])
const auth = useAuth(), owner = auth.profile?.id, epoch = auth.sessionEpoch, revision = auth.profile?.permission_revision
const route = useRoute(), router = useRouter()
const path = '/hr/vehicles/intake'
const plan = ref(null), chosen = ref(null), error = ref(''), issue = ref(''), receipt = ref('')
const pending = ref(false), running = ref(false), saving = ref(false), conflict = ref(false)
const groups = computed(() => plan.value?.groups || [])
const index = computed(() => Math.max(0, groups.value.findIndex(g => g.key === chosen.value?.key)))
const profileIds = computed(() => new Set(groups.value.filter(g => g.kind === 'profile').map(g => g.vehicle_id)))
const sourceNumbers = computed(() => new Set(groups.value.filter(g => g.kind !== 'profile').flatMap(g => (g.sources || []).map(a => a.sp_no))))
let controller, nextIndex, initial = true, disposed = false
const valid = () => !disposed && !sessionChanged() && owner === auth.profile?.id && auth.sessionEpoch === epoch &&
  auth.profile?.permission_revision === revision && auth.hasSection('hr','vehicles') && auth.can('hr:write') &&
  auth.profile?.data_scope === 'all' && props.data.can_match && props.data.can_write
// 当前账号本标签页只记住推迟处理的清单版本，不存车牌、人员、审批内容或表单草稿。
const deferKey = 'vehicle-intake-deferred-' + owner
function deferred() {
  try {
    const value = JSON.parse(sessionStorage.getItem(deferKey) || '[]')
    return Array.isArray(value) ? value : []
  } catch { return [] }
}
function later() {
  if (saving.value) return
  if (chosen.value?.version && valid()) {
    try { sessionStorage.setItem(deferKey, JSON.stringify([...new Set([...deferred(), chosen.value.version])].slice(-100))) }
    catch { /* 禁用浏览器存储时仍能关闭 */ }
  }
  close()
}
function close() {
  chosen.value = null
  issue.value = ''
  nextIndex = undefined
}
function open(group) {
  if (!valid() || !group || saving.value) return
  issue.value = ''
  conflict.value = false
  emit('opened')
  chosen.value = group
}
function forVehicle(id) { open(groups.value.find(g => g.kind === 'profile' && g.vehicle_id === id)) }
function forApproval(number) { open(groups.value.find(g => g.kind !== 'profile' && g.sources?.some(a => a.sp_no === number))) }
defineExpose({profileIds,sourceNumbers,forVehicle,forApproval})
function display(result) {
  plan.value = result
  // 按整理中心指定的版本定位，不把失效链接落到其它审批组。
  if (route.query.review) {
    const { review, ...query } = route.query
    const group = groups.value.find(g => g.version === review && (!props.vehicleId || g.vehicle_id === props.vehicleId))
    initial = false
    router.replace({ query })
    if (group) open(group)
    else { close(); receipt.value = '该组资料已有变化，请按最新清单核对。' }
    return
  }
  if (!groups.value.length) { close(); initial = false; return }
  if (nextIndex != null) {
    const pos = Math.min(nextIndex, groups.value.length - 1)
    nextIndex = undefined
    open(groups.value[pos])
  } else if (initial) {
    const group = props.vehicleId ? groups.value.find(g => g.vehicle_id === props.vehicleId) : groups.value[0]
    if (group && !deferred().includes(group.version)) open(group)
  } else if (chosen.value && !groups.value.some(g => g.key === chosen.value.key && g.version === chosen.value.version)) {
    conflict.value = true
    issue.value = '相关审批或车辆已变化，请重新获取清单后核对。'
  }
  initial = false
}
async function load() {
  if (!valid() || saving.value || running.value) return
  controller?.abort()
  const req = new AbortController()
  controller = req
  pending.value = true
  error.value = ''
  try {
    const result = await api.get(path, null, { signal:req.signal, silent:true })
    if (valid() && !req.signal.aborted) display(result)
  } catch (e) {
    if (!valid() || req.signal.aborted) return
    close()
    plan.value = null
    error.value = e.message || '无法读取整理清单。'
  } finally { if (!req.signal.aborted) pending.value = false }
}
function reload() {
  const pos = index.value
  close()
  nextIndex = pos
  emit('refresh')
}
async function run() {
  if (!valid() || running.value || pending.value || props.disabled) return
  running.value = true
  receipt.value = ''
  try {
    const result = await api.post(path + '/run', {}, { silent:true, timeout:120000 })
    if (!valid()) return
    receipt.value = '本次新增 ' + (result.created || 0) + ' 辆。'
    nextIndex = 0
    emit('refresh')
  } catch (e) {
    if (valid()) error.value = e.message || '整理失败，请重试。'
  } finally { running.value = false }
}
async function confirm(payload) {
  if (!chosen.value || !valid() || conflict.value || saving.value || pending.value || props.disabled) return
  const current = chosen.value
  saving.value = true
  issue.value = ''
  try {
    const result = await api.post(path + '/confirm', {key:current.key,version:current.version,...payload}, {silent:true})
    if (!valid()) return
    receipt.value = result.kept ? '已保留 ' + result.kept + ' 笔共用审批，未指定单车。' : current.kind === 'profile' ? '车辆资料已更新。' : '已确认关联 ' + result.linked + ' 笔审批。'
    const pos = index.value
    close()
    nextIndex = pos
    emit('refresh')
  } catch (e) {
    if (!valid()) return
    if ([40301,40401].includes(e.code)) { close(); emit('refresh'); return }
    issue.value = e.message || '提交未完成，已保留修改。'
    conflict.value = e.code === 40901
  } finally { saving.value = false }
}
watch(() => props.data, load, {immediate:true})
watch(() => route.query.review, review => { if (review && !props.disabled) load() })
onBeforeUnmount(() => { disposed = true; controller?.abort(); plan.value = chosen.value = null })
</script>

<style scoped>
.intake-strip, .actions, .review-nav, .review-nav > div:last-child { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
.intake-strip { border:1px solid #d9e2ef; border-radius:12px; background:#f4f7fc; padding:14px 16px; gap:12px; }
.marker { display:grid; place-items:center; width:38px; height:38px; border-radius:10px; background:#e6edfa; font-size:19px; color:#254584; }
.text { display:grid; flex:1 1 210px; gap:4px; }
.text strong { font-size:14px; color:#24395d; }
.text span, .text small, .receipt { font-size:12px; color:#61728d; }
.text small, .receipt { color:#27674f; }
.text .error { color:var(--jc-down); }
.actions .el-button { margin-left:0; }
:global(.intake-dialog.el-dialog) { max-height:92dvh; display:flex; flex-direction:column; border-radius:15px; min-height:0; overflow:hidden; }
:global(.intake-dialog .el-dialog__body) { display:flex; flex-direction:column; min-height:0; }
.review-nav { flex-wrap:nowrap; padding:0 0 12px; border-bottom:1px solid #e7eaf0; }
.review-nav > div:last-child { flex:none; flex-wrap:nowrap; font-size:12px; }
.review-nav button { display:grid; place-items:center; width:30px; height:30px; border:1px solid #d9e1ec; background:#fff; color:#263f79; border-radius:8px; cursor:pointer; }
.review-nav button:disabled { opacity:.4; cursor:auto; }
.receipt { padding:6px 0; }
@container (max-width:560px) { .intake-strip {padding:12px;} .actions .el-button {font-size:12px; padding:6px 9px; min-height:37px;} }
@media(max-width:480px) {
  .review-nav { flex-wrap:wrap; }
  .review-nav > div:last-child { width:100%; justify-content:space-between; }
  .review-nav button { width:36px; height:34px; }
}
</style>
