<template>
  <el-dialog append-to-body destroy-on-close :model-value="modelValue" :title="dialogTitle"
    :width="editing ? 'min(830px, 96vw)' : personal ? 'min(690px, 96vw)' : 'min(1060px, 96vw)'" class="import-decision" :class="{ 'personal-decision': personal }" :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" @update:model-value="$emit('update:modelValue', $event)">
    <div v-loading="loading" class="decision" data-audit-private ref="scroll">
      <div v-if="failure" class="message warning" role="alert">
        {{ failure }}
        <el-button v-if="conflict" link type="primary" :disabled="busy" @click="refresh">读取最新清单</el-button>
      </div>
      <p v-if="rechecked && !failure" role="status" class="rechecked">{{ canDecide ? '已重新核对，请检查更新后的清单。尚未写入。' : '已重新核对，仍需处理以下问题。' }}</p>
      <b v-if="batch && !batch.sensitive">{{ batch.filename }}</b>
      <p v-if="plan?.auto_import?.reason && plan.auto_import.reason !== plan.summary" class="warning">{{ plan.auto_import.reason }}</p>
      <template v-if="plan?.version">
        <ImportCorrection v-if="editing && editable" :key="editorEpoch" ref="editor" :step="editable"
                          :columns="plan.columns || []" :busy="busy || conflict" />
        <template v-else>
          <p v-if="!knowledge && plan.summary" class="lead">{{ plan.summary }}</p>
          <p class="jc-muted jc-small">{{ plan.reason }}</p>
          <div v-if="!knowledge && plan.totals" class="counts">
            <div><b>{{ plan.totals.new }}</b><span>条业务记录</span></div>
            <div><b>{{ plan.totals.knowledge }}</b><span>份原件归档</span></div>
            <div><b>{{ plan.totals.duplicate }}</b><span>{{ smart ? '项重复' : '项重复将跳过' }}</span></div>
            <div><b>{{ plan.totals.error }}</b><span>条异常不导入</span></div>
          </div>
          <el-alert v-if="plan.totals?.duplicate" type="warning" :closable="false"
            :title="smart ? `发现 ${plan.totals.duplicate} 项重复内容，整批未写入。请核对源表。` : `发现 ${plan.totals.duplicate} 项重复内容，将跳过，不会覆盖或重复记账。`" />
          <el-alert v-if="plan.error" type="warning" :closable="false" :title="plan.error" class="mt-16" />
          <p v-for="(warning, i) in plan.warnings" :key="i" class="jc-small warning">{{ warning }}</p>
          <details v-if="plan.columns?.length" class="mapping" open>
            <summary>原列与系统字段</summary>
            <div v-for="(col,i) in plan.columns" :key="i">
              <span>{{ col.header }}</span><span aria-hidden="true">→</span><b>{{ col.label || '未对应' }}{{ col.unit ? '（' + col.unit + '）' : '' }}</b>
            </div>
          </details>
          <section v-for="(step, index) in plan.steps" :key="index" class="destination">
            <div class="jc-row between"><h3>{{ step.kind === 'knowledge' ? '知识原件归档' : step.title }}</h3>
              <StatusPill v-if="step.state === 'executed'" text="已完成" tone="up" />
              <StatusPill v-else-if="step.duplicate || step.state === 'duplicate'" :text="personal ? '发现重复' : '重复，跳过'" tone="warn" />
              <StatusPill v-else :text="canDecide ? '等待你的决定' : mayRevise ? '待补充' : '只读清单'" tone="info" />
            </div>
            <template v-if="step.kind === 'ledger'">
              <p class="jc-small">{{ step.reason }}</p>
              <p class="jc-small jc-muted">{{ step.source?.startsWith('正文提取-') ? '文件正文' : step.source }} · 共 {{ step.stats.total }} 行，新增 {{ step.stats.importable }} 行，
                重复 {{ step.stats.duplicate }} 行，异常 {{ step.stats.error }} 行，分组及合计等跳过 {{ step.stats.skipped_rows?.length || 0 }} 行。</p>
              <el-table :data="visibleRows(step)" size="small" max-height="300">
                <el-table-column label="行" prop="_row" width="52" />
                <el-table-column v-for="field in step.fields" :key="field.key" :label="columnLabel(field, step)" min-width="140">
                  <template #default="{ row }">{{ format(field.key, row[field.key]) }}</template>
                </el-table-column>
                <el-table-column label="处理说明" min-width="240"><template #default="{ row }">
                  <span :class="row._status === 'error' ? 'warning' : 'jc-muted'">
                    {{ [...(row._issues || []), ...(row._warnings || [])].join('；') || '校验通过' }}
                  </span>
                </template></el-table-column>
              </el-table>
              <p v-if="step.preview_truncated" class="jc-small jc-muted">此处展示部分记录，优先显示待核对行。确认时将复核所有记录。</p>
              <div v-for="item in step.payment_plans" :key="item.row" class="jc-small">
                第 {{ item.row }} 行合同回款计划：{{ item.stages.map(s => `${s.name} ${s.amount} 元，${s.due_date || '按原文条件'}`).join('；') }}。
                这是应收计划，不记为已到账。
              </div>
              <p v-for="item in step.linked_projects" :key="`project-${item.row}`" class="jc-small">
                第 {{ item.row }} 行合同将关联本份资料中的项目「{{ item.name }}」，项目编码在确认后生成。
              </p>
            </template>
            <template v-else-if="step.kind === 'knowledge'">
              <p>{{ step.title }} → {{ step.category }}<span v-if="step.subcategory"> / {{ step.subcategory }}</span></p>
              <p class="jc-small">{{ step.summary }}</p>
              <p v-if="personal || plan.auto_import?.destination === 'knowledge'" class="jc-small jc-muted">个人范围，平台授权管理人员可按权限查看。保留原件和全文。
                <template v-if="canDecide">{{ step.will_publish ? '确认后保存到个人知识库。' : '确认保存后提交分类审核人审核，通过后进入知识检索。' }}</template></p>
              <p v-else class="jc-small jc-muted">{{ step.visibility === 'private' ? '仅本人可见' : '本部门可见' }}；保留原件和全文。
                {{ step.will_publish ? '确认后发布并建立知识索引。' : '确认后提交分类审核，审核通过后进入知识检索。' }}</p>
            </template>
            <template v-else><p>{{ step.summary }}</p><p v-for="field in step.display_fields" :key="field.label" class="jc-small">{{ field.label }}：{{ field.value }}</p></template>
          </section>
          <div v-if="!personal && canDecide && plan.impacts?.length" class="impact">
            <b>确认后会同步到</b>
            <p class="jc-small">{{ plan.impacts.map(x => x.label).join('、') }}。小聚按当前账号权限查询实际结果。</p>
            <p v-if="!smart && !knowledge" class="jc-small jc-muted">历史合同按签约日期统计。回款计划不会计入实际到账，已生成的报表保留原有快照。</p>
          </div>
          <el-alert v-if="needsHandler && !smart" type="info" :closable="false" title="你确认后会自动交给有权限的资料整理人执行，不会越过业务权限。" />
          <p v-if="canDecide" class="question">是否按以上清单导入？</p>
        </template>
      </template>
      <p v-else-if="batch?.sensitive">{{ batch.next_step || batch.note }}</p>
      <p v-else-if="!loading" class="jc-muted">小聚还在整理，完成后会显示具体清单。</p>
    </div>
    <template v-if="!batch?.sensitive && (canDecide || mayRevise)" #footer>
      <div class="review-actions" data-audit-private>
        <template v-if="editing">
          <el-button :disabled="busy" @click="editing = false">{{ editor?.dirty ? '放弃修改' : '返回清单' }}</el-button>
          <el-button type="primary" :loading="busy" :disabled="!editor?.dirty || !!editor?.warning || conflict" @click="revise">重新核对</el-button>
        </template>
        <template v-else>
          <el-button v-if="canDecide" :disabled="busy || conflict" @click="decide(false)">否，不导入</el-button>
          <el-button v-if="mayRevise" :disabled="busy || conflict" @click="edit">{{ canDecide ? '修改内容' : '补充资料' }}</el-button>
          <el-button v-if="canDecide" type="primary" :loading="busy" :disabled="conflict" @click="decide(true)">
            {{ knowledge ? (knowledge.will_publish ? '确认保存到个人知识库' : '确认保存并送审') : needsHandler ? '是，交由授权人导入' : plan?.state === 'attention' ? '是，继续未完成部分' : '是，按清单导入' }}
          </el-button>
        </template>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch, nextTick } from 'vue'
import { ElMessage } from 'element-plus'
import api, { sessionChanged } from '@/api/client'
import { BUSINESS_LINES } from '@/utils/format'
import { useAuth } from '@/store/auth'
import { canRevise, correctionStep, isOwner, smartPlan } from '@/composables/importPlan'
import ImportCorrection from './ImportCorrection.vue'

const props = defineProps({ modelValue: Boolean, batchId: Number, personal: Boolean, readonly: Boolean })
const endpoint = id => (props.personal ? '/imports/wecom/batches/' : '/imports/') + id
const emit = defineEmits(['update:modelValue', 'decided', 'revised'])
const auth = useAuth()
const batch = ref(null), loading = ref(false), busy = ref(false), scroll = ref(), editor = ref()
const editorEpoch = ref(0)
const failure = ref(''), conflict = ref(false), rechecked = ref(false), editing = ref(false)
const plan = computed(() => batch.value?.sensitive ? undefined : batch.value?.agent_plan)
const smart = computed(() => props.personal || smartPlan(batch.value))
const knowledge = computed(() => smart.value && plan.value?.steps?.find(step => step.kind === 'knowledge'))
const editable = computed(() => correctionStep(batch.value))
const mayRevise = computed(() => !props.readonly && canRevise(batch.value, auth.profile?.id))
const dialogTitle = computed(() => batch.value?.sensitive ? '个人资料' : editing.value ? '补充导入资料' :
  props.personal ? '核对企微导入清单' : plan.value?.state === 'completed' ? '导入回执' : '小聚已整理')
const needsHandler = computed(() => plan.value?.steps?.some(s => s.kind === 'ledger' && s.stats?.importable && !s.can_import))
const canDecide = computed(() => !props.readonly && ['draft', 'attention'].includes(plan.value?.state) &&
  batch.value?.actions?.includes('confirm_agent') && plan.value?.auto_import?.can_confirm !== false &&
  (!smart.value || (isOwner(batch.value, auth.profile?.id) && !needsHandler.value && batch.value?.status === 'pending')))
function columnLabel(field, step) {
  const type = step.editable_fields?.find(f => f.key === field.key)?.type
  return type === 'money' ? field.label + '（元）' : field.label
}
function visibleRows(step) {
  if (!step.review_rows?.length) return step.preview || []
  return [...new Map([...step.review_rows, ...(step.preview || [])].map(row => [row._row, row])).values()]
}
const format = (key, value) => value == null ? '—' : key === 'business_line' ? (BUSINESS_LINES[value] || value) : value
let generation = 0, controller
const current = turn => turn === generation && props.modelValue && !sessionChanged()
function accept(item) {
  if (item?.id !== props.batchId || ((props.personal || smartPlan(item)) && !isOwner(item, auth.profile?.id))) {
    batch.value = null
    emit('update:modelValue', false)
    return false
  }
  editorEpoch.value++
  batch.value = item
  conflict.value = false
  failure.value = ''
  editing.value = mayRevise.value && !canDecide.value
  nextTick(() => scroll.value?.scrollTo(0, 0))
  return true
}
function error(err, turn) {
  if (!current(turn)) return
  if (err.staleSession || [40101, 40102, 40301, 40401].includes(err.code)) {
    batch.value = null
    emit('update:modelValue', false)
    ElMessage.warning('当前账号已无法访问这份清单，请刷新记录')
    return
  }
  conflict.value = err.code === 40901
  failure.value = err.message || '核对未完成，请重试'
  nextTick(() => scroll.value?.scrollTo(0, 0))
}
async function refresh() {
  if (!props.modelValue || !props.batchId || busy.value) return
  const turn = ++generation
  controller?.abort()
  controller = new AbortController()
  loading.value = true
  try {
    const item = await api.get(endpoint(props.batchId), {}, { signal: controller.signal, silent: true })
    if (current(turn)) { rechecked.value = false; accept(item) }
  } catch (err) {
    error(err, turn)
    if (current(turn) && !batch.value) conflict.value = true
  } finally { if (turn === generation) loading.value = false }
}
watch(() => [props.modelValue, props.batchId, props.personal], ([open, id], _, cleanup) => {
  batch.value = null
  loading.value = busy.value = conflict.value = editing.value = rechecked.value = false
  failure.value = ''
  cleanup(() => { controller?.abort(); generation++ })
  if (open && id) refresh()
}, { immediate: true })
watch([() => auth.profile?.id, () => auth.profile?.permission_revision, () => auth.sessionEpoch], () => {
  controller?.abort()
  generation++
  batch.value = null
  emit('update:modelValue', false)
}, { flush: 'sync' })
function edit() {
  if (!mayRevise.value) return
  editing.value = true
  rechecked.value = false
  nextTick(() => scroll.value?.scrollTo(0, 0))
}
async function revise() {
  if (!current(generation) || !editing.value || !mayRevise.value || busy.value || conflict.value) return
  const changes = editor.value?.payload()
  if (!changes) return
  const turn = generation
  busy.value = true
  try {
    const item = await api.post(endpoint(props.batchId) + '/revise', { version: plan.value.version, ...changes },
      { silent: true, signal: controller.signal })
    if (current(turn) && accept(item)) {
      rechecked.value = true
      emit('revised', item)
    }
  } catch (err) { error(err, turn) }
  finally { if (turn === generation) busy.value = false }
}
async function decide(approve) {
  if (!current(generation) || busy.value || conflict.value || editing.value || !canDecide.value || batch.value?.id !== props.batchId) return
  const turn = generation
  busy.value = true
  try {
    const item = await api.post(endpoint(props.batchId) + '/decision', { version: plan.value.version, approve },
      { silent: true, signal: controller.signal })
    if (!current(turn)) return
    ElMessage.success(item.status === 'processing' ? '已确认，正在处理，请查看实际进度' : item.note || (approve ? '已确认' : '已取消导入'))
    window.dispatchEvent(new CustomEvent('business-data-changed'))
    emit('decided', item)
    emit('update:modelValue', false)
  } catch (err) { error(err, turn) }
  finally { if (turn === generation) busy.value = false }
}
</script>

<style scoped>
.review-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.review-actions .el-button + .el-button { margin-left: 0; }
.message, .rechecked { margin: 0 0 12px; line-height: 1.6; font-size: 13px; }
.rechecked { color: var(--jc-brand); }
.decision { overflow-wrap: anywhere; }
:global(.import-decision .el-dialog__footer) { padding-top: 12px; }

:global(.import-decision.el-dialog) { margin: 5vh auto; max-height: 90dvh; display:flex; flex-direction:column; }
:global(.import-decision .el-dialog__body) { min-height:0; overflow:auto; overflow-wrap:anywhere; }
:global(.import-decision .el-dialog__footer) { display:flex; justify-content:flex-end; gap:7px; flex-wrap:wrap; }
:global(.import-decision .el-dialog__footer .el-button) { margin-left:0; }
.mapping { margin:14px 0; border-radius:8px; background:#f5f7fb; padding:10px 12px; }
.mapping summary { color:var(--jc-brand); cursor:pointer; }
.mapping div { display:grid; grid-template-columns:minmax(0,1fr) auto minmax(0,1fr); gap:10px; margin-top:8px; font-size:13px; color:#52647c; }
.mapping b { color:#263b5e; font-weight:500; }
.decision { min-height: 120px; max-height: 62vh; overflow-y: auto; padding-right: 6px; }
.lead { font-size: 16px; line-height: 1.7; margin-top: 0; }
.counts { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin: 20px 0; }
.counts div { border: 1px solid var(--jc-line); border-radius: 8px; padding: 14px; display: flex; flex-direction: column; gap: 6px; }
.counts b { font-size: 26px; color: var(--jc-brand); }
.counts span { font-size: 12px; color: var(--jc-ink-2); }
.destination { border-top: 1px solid var(--jc-line); padding: 16px 0; }
.destination h3 { margin: 0; font-size: 15px; }
.destination pre { white-space: pre-wrap; font-size: 12px; padding: 12px; background: var(--jc-bg); }
.warning { color: var(--jc-warn); }
.impact { background: var(--jc-brand-50); padding: 16px; border-radius: 8px; margin: 12px 0; }
.question { font-size: 17px; font-weight: 600; margin: 22px 0 4px; }
@media(max-width: 600px) { .counts { grid-template-columns: repeat(2, 1fr); gap: 8px; } .counts div { padding: 10px; } }
</style>
