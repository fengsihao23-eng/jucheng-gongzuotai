<template>
  <section ref="tray" v-if="rows.length || error || manual" class="sync-tray jc-noprint" aria-label="我的企微导入进度" data-audit-private>
    <header>
      <button type="button" class="summary" :aria-expanded="expanded" @click="expanded = !expanded">
        <el-icon><Connection /></el-icon>企微同步
        <span v-if="running.length">{{ running.length }} 份处理中</span>
        <span v-if="toReview.length" class="warn">{{ toReview.length }} 份待核对</span>
        <span v-if="completed" class="ok">{{ completed }} 份已完成</span>
        <el-icon><component :is="expanded ? ArrowUp : ArrowDown" /></el-icon>
      </button>
      <button type="button" class="refresh" :disabled="loading" @click="load">刷新记录</button>
      <button type="button" aria-label="关闭同步进度" @click="reset"><el-icon><Close /></el-icon></button>
    </header>
    <p v-if="error" role="alert" class="error">{{ error }}</p>
    <p v-else-if="manual && !rows.length" role="status">{{ loading ? '正在读取本人的导入记录…' : '暂无个人导入记录。' }}</p>
    <div v-if="expanded" class="list">
      <article v-for="item in rows" :key="item.id">
        <div><b>{{ item.filename }}</b><p>{{ detail(item) }}</p></div>
        <StatusPill :text="label(item)" :tone="tone(item)" />
        <el-button v-if="needsReview(item)" type="primary" plain size="small" @click="review(item)">{{ actionLabel(item) }}</el-button>
        <el-button v-if="!needsReview(item) && item.agent_plan?.steps?.length && !item.sensitive && !processing(item)" size="small" @click="inspect(item)">查看清单</el-button>
        <el-button v-if="canRetry(item)" :loading="retrying === item.id" :disabled="!!retrying" size="small" @click="retry(item)">重新整理</el-button>
        <el-button v-if="item.sensitive && auth.can('hr:write') && auth.hasSection('hr','employees')" link type="primary" @click="router.push('/hr?tab=employees')">前往员工档案</el-button>
      </article>
    </div>
    <ImportDecision v-model="open" :batch-id="id" :readonly="readonly" personal @revised="updatedPlan" @decided="track" />
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowDown, ArrowUp, Close, Connection } from '@element-plus/icons-vue'
import { useAuth } from '@/store/auth'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'
import api, { sessionChanged } from '@/api/client'
import ImportDecision from './ImportDecision.vue'
import { actionLabel, needsAction } from '@/composables/importPlan'

const auth = useAuth(), router = useRouter()
const tray = ref(null), manual = ref(false), retrying = ref(null)
const rows = ref([]), error = ref(''), expanded = ref(true), loading = ref(false)
const id = ref(null), open = ref(false), picker = ref(false), readonly = ref(false)
const reviewed = new Set(), finished = new Set()
let owner, epoch, timer, active, request = 0
const auto = item => item.agent_plan?.auto_import
const processing = item => !item.sensitive && (item.status === 'processing' || ['executing','processing'].includes(item.agent_plan?.state))
const done = item => !item.sensitive && !processing(item) && (item.agent_plan?.state === 'completed' || auto(item)?.state === 'completed')
const needsReview = item => !processing(item) && !done(item) && needsAction(item, auth.profile?.id)
const canRetry = item => !item.sensitive && !processing(item) && !done(item) && !needsReview(item) &&
  item.actions?.some(name => ['analyze_agent','retry_agent'].includes(name))
const running = computed(() => rows.value.filter(processing))
const toReview = computed(() => rows.value.filter(needsReview))
const completed = computed(() => rows.value.filter(done).length)
const key = item => item.id + ':' + item.agent_plan?.version
const label = item => processing(item) ? '处理中' : needsReview(item) ? '待核对' : done(item) ? '已完成' : item.status_name || '待处理'
const tone = item => processing(item) ? 'info' : needsReview(item) ? 'warn' : done(item) ? 'up' : ''
function detail(item) {
  if (item.sensitive) return item.stage === 'withdrawn' ? '资料已撤回。' : '个人资料不会自动导入，请由本人在人事中心核对。'
  if (canRetry(item)) return (item.note || auto(item)?.reason || '暂时无法导入') + '。重新整理后需本人核对。'
  if (processing(item)) return '小聚正在检查资料和可写入的业务记录。'
  if (needsReview(item)) return auto(item)?.reason || item.agent_plan.summary || '请核对内容和导入范围。'
  if (done(item)) {
    if (auto(item)?.destination === 'knowledge') return auto(item).will_publish ? '已保存到个人知识库' : '已保存并提交分类审核'
    const count = auto(item)?.imported
    const message = item.note || item.next_step || item.agent_plan.summary
    return [typeof count === 'number' ? (auto(item).automatic ? '自动写入 ' : '已写入 ') + count + ' 条' : '', message].filter(Boolean).join(' · ') || '已完成处理。'
  }
  return item.note || item.next_step || auto(item)?.reason || item.status_name
}
function valid() {
  return !!active && !active.signal.aborted && !sessionChanged() && auth.profile?.id === owner && auth.sessionEpoch === epoch
}
function reset() {
  active?.abort()
  clearTimeout(timer)
  request++
  loading.value = open.value = manual.value = false
  rows.value = []
  error.value = ''
  retrying.value = null
  reviewed.clear()
  finished.clear()
}
function begin() {
  if (!valid()) {
    owner = auth.profile?.id
    epoch = auth.sessionEpoch
    active = new AbortController()
  }
  expanded.value = true
  load()
}
function showRecords() {
  manual.value = expanded.value = true
  nextTick(() => tray.value?.scrollIntoView({block:'start'}))
}
function inspect(item) {
  if (!valid() || item.sensitive || item.uploader_id !== owner) return
  readonly.value = true
  id.value = item.id
  open.value = true
}
function review(item) {
  if (!valid() || !needsReview(item)) return
  readonly.value = false
  reviewed.add(key(item))
  id.value = item.id
  open.value = true
}
function next() {
  if (picker.value || open.value || !valid()) return
  const item = toReview.value.find(item => !reviewed.has(key(item)))
  if (item) review(item)
}
function setPicker(value) { picker.value = value; if (!value) next() }
watch(open, value => { if (!value) next() })
function schedule() {
  clearTimeout(timer)
  if (valid() && running.value.length) timer = setTimeout(load, 2800)
}
function update(list) {
  rows.value = list.filter(item => item.uploader_id === owner && !item.hidden).slice(0, 20)
  for (const item of rows.value) {
    if (done(item) && !finished.has(key(item))) {
      finished.add(key(item))
      announceBusinessChange()
    }
  }
  if (open.value && !(readonly.value ? rows.value : toReview.value).some(item => item.id === id.value)) open.value = false
  nextTick(next)
  schedule()
}
function updatedPlan(item) {
  reviewed.add(key(item))
  track(item)
}
function track(item) {
  if (!valid() || !item?.id || item.uploader_id !== owner) return
  request++
  loading.value = false
  expanded.value = true
  update([item, ...rows.value.filter(r => r.id !== item.id)])
}
async function retry(item) {
  if (!valid() || retrying.value || !canRetry(item)) return
  const signal = active.signal
  error.value = ''
  retrying.value = item.id
  try {
    const value = await api.post('/imports/wecom/batches/' + item.id + '/retry', {}, { silent:true, signal })
    if (!valid() || signal.aborted) return
    reviewed.delete(key(item))
    track(value)
  } catch (e) {
    if (valid() && !signal.aborted) error.value = e.message || '重新整理失败，请刷新后重试。'
  } finally { if (!signal.aborted) retrying.value = null }
}
async function load() {
  if (!valid() || loading.value) return
  const turn = ++request
  loading.value = true
  error.value = ''
  try {
    const value = await api.get('/imports/wecom/batches', { limit:20 }, { silent:true, signal:active.signal })
    if (valid() && turn === request) update(value.items || [])
  } catch (e) {
    if (valid() && turn === request) {
      if (e.code === 40301 || e.data?.binding_state) { reset(); return }
      error.value = '暂时无法读取个人导入进度，请刷新重试。'
      schedule()
    }
  } finally { if (turn === request) loading.value = false }
}
onBeforeUnmount(reset)
defineExpose({ begin, track, reset, setPicker, showRecords })
</script>

<style scoped>
.sync-tray { scroll-margin-top: 66px; margin: 14px var(--jc-page-pad) 0; padding: 10px 16px; background: #fff; border:1px solid var(--jc-line); border-radius:12px; font-size:13px; }
header,button,.list article { display:flex; align-items:center; gap:9px; flex-wrap:wrap; }
button { border:0; background:none; color:var(--jc-brand); font:inherit; cursor:pointer; padding:4px 0; }
.summary { font-weight:600; }
.summary span { font-weight:400; color:#697589; }
.summary span.warn { color:var(--jc-warn); }
.summary span.ok { color:var(--jc-up); }
.refresh { margin-left:auto; }
.list { max-height:230px; overflow:auto; margin-top:5px; }
.list article { padding:9px 0; border-top:1px solid var(--jc-line-2); }
.list article > div { flex:1 1 200px; overflow-wrap:anywhere; }
p { margin:4px 0 0; font-size:12px; line-height:1.6; color:#59667a; }
.error { color:var(--jc-down); }
</style>
