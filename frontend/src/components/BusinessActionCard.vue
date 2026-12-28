<template>
  <article class="business-action" :class="[action.state, { focused: isFocused }]" :data-action-id="action.id" aria-label="业务操作确认单">
    <button type="button" class="action-toggle" :aria-expanded="expanded" :aria-controls="detailsId" @click="expanded = !expanded">
      <el-icon class="symbol"><component :is="action.state === 'executed' ? CircleCheck : pending ? EditPen : Tickets" /></el-icon>
      <b>{{ feedback ? '运营任务反馈' : action.title }}</b>
      <span class="state">{{ labels[action.state] || action.state }}</span>
      <el-icon class="chevron"><ArrowDown /></el-icon>
    </button>
    <section v-if="expanded" :id="detailsId" class="details">
      <div v-if="feedback && targets.任务" class="subject">
        <div><small>{{ targets.项目 }}</small><strong>{{ targets.任务 }}</strong></div>
        <button type="button" class="go" @click="go">查看任务 <el-icon><TopRight /></el-icon></button>
        <div v-if="!action.verified" class="tags">
          <span>负责人 {{ targets.负责人 }}</span><span>{{ targets.当前状态 }} · {{ targets.当前进度 }}%</span>
          <span :class="{ late: targets.逾期 }">{{ targets.截止日期 }} 到期{{ targets.逾期 ? ' · 有逾期项' : '' }}</span>
          <span v-if="targets.反馈节点">节点 {{ targets.反馈节点 }}</span>
        </div>
      </div>
      <BusinessData v-else-if="action.targets" :value="action.targets" />
      <p v-if="action.data_mode === 'mock'" class="note">演示环境数据</p>
      <div v-if="action.verified" class="verified">
        <strong>已回读并核对反馈</strong>
        <p>{{ action.verified.反馈内容 }}</p>
        <p v-if="action.verified.下一步">下一步 · {{ action.verified.下一步 }}</p>
        <small>反馈 #{{ action.verified.反馈编号 }} · {{ action.verified.状态 }} {{ action.verified.进度 }}% · {{ formatTime(action.verified.记录时间) }}</small>
      </div>
      <template v-else>
        <div v-if="pending && editable.length" class="fields">
          <template v-for="field in editable" :key="field.key">
            <div v-if="field.type === 'nodes'" class="nodes">
              <b>{{ field.label }}</b>
              <label v-for="n in nodes" :key="n.id">
                <input v-model="form[field.key]" type="checkbox" :value="n.id" :disabled="locked" />{{ n.name }}{{ n.overdue ? ' · 逾期' : '' }}
              </label>
            </div>
            <label v-else class="field" :class="{ half: ['number','select'].includes(field.type) }">
              <span>{{ field.label }}<em v-if="required(field)"> *</em></span>
              <select v-if="field.type === 'select'" v-model="form[field.key]" :disabled="locked" :aria-label="field.label">
                <option v-for="(label, key) in field.options" :key="key" :value="field.numeric ? Number(key) : key">{{ label }}</option>
              </select>
              <input v-else-if="field.type === 'number'" v-model.number="form[field.key]" min="0" max="100" type="number" :aria-label="field.label" placeholder="保留已有进度" :disabled="locked" />
              <input v-else-if="field.type === 'date'" v-model="form[field.key]" type="date" :aria-label="field.label" :disabled="locked" />
              <textarea v-else v-model="form[field.key]" :aria-label="field.label" :rows="field.key === 'content' ? 2 : 1" :maxlength="field.limit || 6000"
                :disabled="locked" :placeholder="field.key === 'incomplete_reason' && needsReason ? '请补充实际原因后再提交' : '可在这里修改'" />
              <small v-if="field.key === 'incomplete_reason' && targets.已有原因 && form.incomplete_reason === targets.已有原因">沿用任务中的上次原因，请核对是否仍然适用。</small>
            </label>
          </template>
        </div>
        <details v-if="hasRequest" class="raw" :open="!feedback || !pending || !editable.length">
          <summary>查看完整提交内容</summary><BusinessData :value="requestView" />
        </details>
        <a v-if="action.operation_id === 'imports.decision' && action.request?.path?.batch_id" :href="'/imports?batch=' + Number(action.request.path.batch_id)" target="_blank" rel="noopener noreferrer">查看完整导入清单</a>
        <p v-for="f in action.attachments || []" :key="f.id" class="note">{{ f.filename }} · {{ Math.ceil(f.size / 1024) }} KB</p>
        <details v-if="action.before && !feedback" class="raw"><summary>查看变更前的记录</summary><BusinessData :value="action.before.data" /></details>
      </template>
      <p v-if="pending && action.next_action" class="step">确认后继续 · {{ action.next_action }}。后续业务写入会单独确认。</p>
      <p v-if="error || action.error || pending && issue" class="error" role="alert">{{ error || action.error || issue }}</p>
      <div v-if="pending" class="buttons">
        <button v-if="dirty" type="button" class="primary" :disabled="locked || !!issue" @click="save(false)">{{ deciding ? '正在保存…' : '保存修改' }}</button>
        <button v-else type="button" class="primary" :disabled="locked || !!issue" @click="decide(true)">{{ deciding ? '正在处理…' : '确认执行' }}</button>
        <button v-if="dirty" type="button" :disabled="locked" @click="reset">还原</button>
        <button type="button" :disabled="locked" @click="decide(false)">取消这项操作</button>
        <small>{{ dirty ? '保存后再确认，暂不写入' : '确认前不会提交 · ' + expiry + ' 前有效' }}</small>
      </div>
      <div v-else-if="action.can_reopen" class="buttons">
        <button type="button" class="primary" :disabled="locked" @click="save(true)">重新读取并修改</button><small>按最新任务重新准备，仍需本人确认</small>
      </div>
      <button v-else-if="action.state === 'executed' && action.page && !feedback" type="button" class="go" @click="go">查看业务记录 <el-icon><TopRight /></el-icon></button>
    </section>
  </article>
</template>

<script setup>
import { computed, inject, ref, useId, watch } from 'vue'
import { ArrowDown, CircleCheck, EditPen, Tickets, TopRight } from '@element-plus/icons-vue'
import api from '@/api/client'
import BusinessData from '@/components/BusinessData.vue'

const props = defineProps({ action: { type: Object, required: true }, disabled: Boolean })
const emit = defineEmits(['decision'])
const x = inject('xiaoju', null)
const deciding = ref(false), error = ref(''), expanded = ref(false), detailsId = useId()
const form = ref({}), initial = ref({})
const labels = { pending: '等待你确认', executing: '提交中', executed: '已执行', cancelled: '已取消', expired: '已过期', stale: '记录已变化', failed: '未完成', denied: '权限已变化' }
const pending = computed(() => props.action.state === 'pending')
const isFocused = computed(() => !!props.action.id && x?.focusedActionId === props.action.id)
watch(isFocused, (v) => { if (v) expanded.value = true }, { immediate: true })
const locked = computed(() => deciding.value || props.disabled)
const feedback = computed(() => ['operations.operation_feedback', 'mcp.ops.task_feedback'].includes(props.action.operation_id))
const targets = computed(() => props.action.targets || {})
const nodes = computed(() => targets.value.待完成节点 || [])
const editable = computed(() => (props.action.fields || []).filter(f => f.type !== 'nodes' || nodes.value.length))
const expiry = computed(() => new Date(props.action.expires_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }))
const needsReason = computed(() => feedback.value && form.value.status !== 'done' && (form.value.status === 'blocked' || targets.value.任务超期 ||
  nodes.value.some(n => n.overdue && !form.value.completed_node_ids?.includes(n.id))))
function required(field) {
  return field.required || (field.key === 'incomplete_reason' && needsReason.value)
    || (props.action.operation_id === 'service.set_status' && form.value.status === 3 && ['root_cause_type','solution'].includes(field.key))
}
const issue = computed(() => {
  for (const f of editable.value) if (required(f) && !String(form.value[f.key] ?? '').trim()) return '请填写' + f.label
  if (props.action.operation_id === 'service.set_status' && form.value.status === 4 && props.action.before?.data?.status < 3) return '工单须先解决后再归因'
  if (feedback.value) {
    const { status, progress, completed_node_ids: ids } = form.value
    if (progress !== '' && progress != null && (!Number.isInteger(progress) || progress < 0 || progress > 100)) return '进度应为 0 至 100 的整数'
    if (status !== 'done' && progress === 100) return '进度达到 100% 时请选择已完成'
    if (status === 'done' && nodes.value.some(n => !ids?.includes(n.id))) return '请先核对并勾选所有完成节点'
  }
  return ''
})
const changes = computed(() => Object.fromEntries(editable.value.flatMap(f => {
  let v = form.value[f.key]
  if (JSON.stringify(v) === JSON.stringify(initial.value[f.key])) return []
  if (v === '' && ['number','date'].includes(f.type)) v = null
  return [[f.key, v]]
})))
const dirty = computed(() => !!Object.keys(changes.value).length)
const requestView = computed(() => Object.fromEntries(Object.entries(props.action.request || {}).filter(([k,v]) => k !== 'files' && v !== null && (typeof v !== 'object' || Object.keys(v).length))))
const hasRequest = computed(() => !!Object.keys(requestView.value).length)
const formatTime = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : ''
function go() { if (props.action.page) x?.navigate(props.action.page) }
function reset() {
  const values = {}
  for (const f of editable.value) {
    const value = f.key.split('.').reduce((v,k) => v?.[k], props.action.request?.body)
    values[f.key] = value ?? (f.type === 'nodes' ? [] : '')
  }
  initial.value = JSON.parse(JSON.stringify(values))
  form.value = JSON.parse(JSON.stringify(values))
  error.value = ''
  x?.cardDrafts?.delete(props.action.id)
}
watch(() => [props.action.id, props.action.state, props.action.version].join(':'), () => {
  const draft = x?.cardDrafts?.get(props.action.id)
  reset()
  if (pending.value && draft && draft.version === props.action.version) {
    form.value = JSON.parse(JSON.stringify(draft.form))
  }
  expanded.value = pending.value || !!props.action.can_reopen || !!props.action.verified || props.action.state === 'failed'
}, { immediate: true })
watch(form, () => {
  if (!x?.cardDrafts) return
  if (pending.value && dirty.value) {
    x.cardDrafts.set(props.action.id, { version: props.action.version, form: JSON.parse(JSON.stringify(form.value)) })
  } else x.cardDrafts.delete(props.action.id)
}, { deep: true, immediate: true })
async function save(reopen) {
  if (locked.value) return
  deciding.value = true
  error.value = ''
  try {
    const action = await api.patch('/assistant/business/actions/' + props.action.id, {
      changes: reopen ? {} : changes.value, version: props.action.version || 0, reopen,
    }, { silent: true })
    emit('decision', { action, edited: true }, false)
  } catch (e) {
    error.value = e.message || '没有保存，请核对内容'
    if ([40901,40301].includes(e.code)) emit('decision', null, false)
  } finally { deciding.value = false }
}
async function decide(approve) {
  if (locked.value) return
  deciding.value = true
  error.value = ''
  try {
    const result = await api.post('/assistant/business/actions/' + props.action.id + '/confirm', { approve, version: props.action.version || 0, continue_workflow: !!(approve && props.action.continue_workflow && x?.execution?.id === props.action.task_id) }, { silent: true, timeout: 90000 })
    emit('decision', result, approve)
  } catch (e) {
    error.value = e.message || '未取得执行结果，请先核对业务记录'
    emit('decision', null, false)
  } finally { deciding.value = false }
}
</script>

<style scoped>
.business-action { overflow: hidden; border: 1px solid #dce3ed; border-radius: 15px; margin: 12px 0; background: #fff; font-size: 13px; color: #253248; transition: box-shadow .25s ease, border-color .25s ease; }
.business-action.focused { border-color: var(--jc-brand); box-shadow: 0 0 0 3px color-mix(in srgb, var(--jc-brand) 22%, transparent), 0 6px 18px #1b327514; }
.pending { border-color: #b7c6e2; box-shadow: 0 3px 12px #1b327509; }
button { border: 0; padding: 0; background: none; color: inherit; font: inherit; cursor: pointer; }
button:disabled { cursor: default; opacity: .5; }
.action-toggle { display: flex; width: 100%; align-items: center; gap: 8px; padding: 13px 16px; text-align: left; }
.pending .action-toggle { background: #f2f6fd; }
.symbol { color: var(--jc-brand); font-size: 18px; }
.action-toggle b { flex: 1; font-weight: 600; line-height: 1.5; overflow-wrap: anywhere; }
.state { font-size: 12px; color: #5e7090; }
.pending .state { color: var(--jc-brand); font-weight: 600; }
.executed .state,.executed .symbol { color: #167451; }
.failed .state,.late,.error { color: #b5492c; }
.action-toggle[aria-expanded=true] .chevron { transform: rotate(180deg); }
.details { border-top: 1px solid #e5eaf2; padding: 14px 16px 16px; }
.subject { display: grid; grid-template-columns: 1fr auto; align-items: center; gap: 10px; margin-bottom: 14px; }
.subject strong { display: block; font-size: 16px; margin-top: 5px; overflow-wrap: anywhere; }
.tags { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 5px 14px; color: #637087; font-size: 12px; }
.go { color: var(--jc-brand); font-size: 12px; display: flex; align-items: center; gap: 4px; }
.details { container-type: inline-size; }
.fields { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px 12px; }
.field,.nodes { grid-column: 1 / -1; display: grid; gap: 6px; align-content: start; }
.half { grid-column: span 1; }
.field span,.nodes b { font-weight: 550; }
.field em { font-style: normal; color: #c1432a; }
.field input,.field select,.field textarea { display: block; padding: 8px 10px; width: 100%; min-width: 0; border-radius: 8px; border: 1px solid #dce2eb; color: #263348; font: inherit; line-height: 1.6; background: white; resize: vertical; }
.field select,.field input { height: 38px; }
.field textarea { min-height: 46px; }
.field textarea:focus,.field input:focus,.field select:focus { outline: 2px solid #aebedf; outline-offset: -1px; }
.note,small { font-size: 11.5px; color: #657086; line-height: 1.6; }
.raw { margin-block: 10px; font-size: 12px; }
.raw summary { cursor: pointer; color: #69758a; padding: 4px 0; }
.buttons { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 14px; }
.buttons button { border: 1px solid #dce2eb; padding: 8px 11px; border-radius: 8px; }
.buttons button.primary { background: var(--jc-brand); border-color: var(--jc-brand); color: white; }
.buttons small { margin-left: auto; }
.step { padding: 10px 12px; background: #eff3fc; color: #344877; line-height: 1.6; border-radius: 8px; }
.verified { padding: 13px; background: #eff8f4; color: #17553e; border-radius: 10px; }
.verified p { margin: 8px 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.error { line-height: 1.6; }
@media(max-width:640px) { .details { padding: 12px; } .field input,.field select,.field textarea { font-size: 16px; } }
</style>
