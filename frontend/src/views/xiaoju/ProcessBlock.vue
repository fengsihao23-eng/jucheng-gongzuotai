<!-- 工作过程默认收起，用一行呈现当前步骤；按需展开时间线（含步骤分类徽标与精确耗时），结束后自动收起。 -->
<template>
  <div class="proc execution-card" :data-live="live" :data-task-id="task.id" :data-task-state="task.state">
    <button type="button" class="proc-hd" :aria-expanded="open" :aria-controls="`process-${task.id}`" @click="open = !open">
      <span class="ic" aria-hidden="true">
        <i v-if="live" class="spin" />
        <svg v-else-if="ok" viewBox="0 0 16 16" width="14" height="14"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" /></svg>
        <svg v-else viewBox="0 0 16 16" width="14" height="14"><path d="M8 4.5v4.2M8 11.3v.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" /></svg>
      </span>
      <span class="ttl" :title="title">{{ title }}</span>
      <span v-if="meta" class="meta jc-num">{{ meta }}</span>
      <svg class="chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M5 6.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
    </button>
    <PlanChecklist v-if="showPlan" :plan="task.plan" :task-state="task.state" :live="live" />
    <div v-show="open" :id="`process-${task.id}`" class="proc-bd">
      <ol v-if="task.steps?.length" class="steps">
        <li v-for="(s, i) in task.steps" :key="i" :class="s.state">
          <span class="dot" aria-hidden="true" />
          <div class="body">
            <div class="lbl-row">
              <span class="lbl">{{ s.label }}</span>
              <span v-if="stepKind(s)" class="kind" :class="stepKind(s).tone">{{ stepKind(s).text }}</span>
            </div>
            <span v-if="s.message" class="msg">{{ s.message }}</span>
          </div>
          <div class="right-meta">
            <span v-if="s.duration_ms" class="dur jc-num">{{ formatMs(s.duration_ms) }}</span>
            <span class="st">{{ stepStatus(s) }}</span>
          </div>
        </li>
      </ol>
      <p v-else class="empty">{{ live ? '正在理解你的需求，准备执行…' : '本轮没有额外的执行步骤。' }}</p>
      <slot />
    </div>
    <p v-if="pollError" class="warn" role="status">连接短暂中断，正在重新获取进度…</p>
    <p v-if="live && task.runtime_event === 'auto_compaction_start'" class="warn" role="status">正在整理较早的上下文，随后继续…</p>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import PlanChecklist from '@/components/xiaoju/PlanChecklist.vue'

const props = defineProps({ task: { type: Object, required: true }, live: Boolean, pollError: Boolean, labels: { type: Object, default: () => ({}) } })
const open = ref(false)
watch(() => props.live, (v) => { if (!v) open.value = false })
const state = computed(() => props.task.state || 'running')
const ok = computed(() => state.value === 'succeeded')
const steps = computed(() => props.task.steps || [])
const showPlan = computed(() => {
  const planSteps = props.task.plan?.steps || []
  if (planSteps.length >= 2) return true
  if (props.task.explicit_plan?.length) return true
  if (planSteps.some(s => s.status === 'awaiting_confirmation' || s.action_id)) return true
  return false
})
const title = computed(() => {
  if (state.value === 'waiting_input' && props.task.selection?.matches?.length) return '等待选择任务'
  if (props.live) {
    const cur = [...steps.value].reverse().find((s) => s.state === 'running')
    return cur ? cur.label : props.labels[state.value] || '正在处理'
  }
  return props.labels[state.value] || '已结束'
})
const meta = computed(() => {
  const parts = []
  if (steps.value.length) parts.push(`${steps.value.length} 步`)
  // 确认、保存修改会更新 updated_at，不能把用户核对草稿的时间算进模型执行耗时。
  const sec = Math.round(props.task.metrics?.latency_ms != null ? props.task.metrics.latency_ms / 1000
    : props.task.created_at && props.task.updated_at ? props.task.updated_at - props.task.created_at : 0)
  if (!props.live && sec > 0) parts.push(sec >= 60 ? `${Math.floor(sec / 60)} 分 ${sec % 60} 秒` : `${sec} 秒`)
  return parts.join(' · ')
})
function formatMs(ms) {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}
function stepStatus(s) {
  if (s.state === 'running') return props.live ? '进行中' : '已中止'
  return { succeeded: '完成', failed: '失败', cancelled: '已取消', pending: '待处理' }[s.state] || '待处理'
}
function stepKind(s) {
  if (s.tool === 'create_office_document') return { text: '文档', tone: 'info' }
  if (s.tool === 'prepare_task_feedback') return { text: '任务反馈', tone: 'brand' }
  if (s.tool === 'render_chart_artifact') return { text: '图表', tone: 'brand' }
  if (s.tool === 'render_table_artifact') return { text: '报表', tone: 'up' }
  if (s.tool === 'workspace_tool') return { text: '沙箱文件', tone: 'info' }
  if (s.tool === 'execute_business_operation') return { text: '业务接口', tone: 'brand' }
  return null
}
</script>

<style scoped>
/* 根节点也会匹配父级 scoped 样式，进度状态只用 data 属性。 */
.proc { box-sizing: border-box; width: 100%; min-width: 0; height: auto; margin: 0 0 16px; font-size: 13px; container-type: inline-size; }
.proc-hd {
  display: flex; align-items: center; gap: 7px; width: fit-content; max-width: 100%;
  min-height: 30px; padding: 4px 10px 4px 8px; border: 1px solid var(--jc-line-2); border-radius: 999px;
  background: var(--jc-surface-2); color: var(--jc-ink-2); font: inherit; text-align: left; cursor: pointer;
  transition: border-color .15s, background .15s;
}
.proc-hd:hover { background: var(--jc-surface); border-color: var(--jc-line); color: var(--jc-ink); }
.ic { flex-shrink: 0; display: grid; place-items: center; width: 15px; height: 15px; color: var(--jc-up); }
.proc:not([data-live=true]):not([data-task-state=succeeded]) .ic { color: var(--jc-warn); }
.spin { width: 12px; height: 12px; border: 1.6px solid var(--jc-line); border-top-color: var(--jc-brand); border-radius: 50%; animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
.ttl { min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-weight: 500; }
.proc[data-live=true] .ttl { color: var(--jc-brand); }
.meta { flex: none; color: var(--jc-ink-3); font-size: 11.5px; white-space: nowrap; }
.chev { flex: none; color: var(--jc-ink-3); transition: transform .15s; }
.proc-hd[aria-expanded=true] .chev { transform: rotate(180deg); }
.proc-bd { margin-top: 8px; box-sizing: border-box; width: 100%; min-width: 0; padding: 8px 16px 8px 32px; border: 1px solid var(--jc-line-2); border-radius: 12px; background: var(--jc-surface); }
.steps { list-style: none; margin: 0; padding: 0; position: relative; }
.steps::before { content: ''; position: absolute; left: -17px; top: 8px; bottom: 8px; width: 1px; background: var(--jc-line); }
.steps li { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px 14px; align-items: start; padding: 7px 0; }
.dot { position: absolute; left: -20px; top: 14px; width: 7px; height: 7px; border-radius: 50%; background: var(--jc-line); box-shadow: 0 0 0 3px var(--jc-surface); }
.steps li.succeeded .dot { background: var(--jc-up); }
.proc[data-live=true] .steps li.running .dot { background: var(--jc-brand); animation: pulse 1.2s ease-in-out infinite; }
.steps li.pending .dot,.steps li.failed .dot { background: var(--jc-warn); }
@keyframes pulse { 50% { opacity: .35; } }
.body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.lbl-row { min-width: 0; line-height: 1.55; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.lbl { min-width: 0; max-width: 100%; overflow-wrap: anywhere; color: var(--jc-ink); font-weight: 500; }
.kind { flex: none; white-space: nowrap; padding: 0 6px; border-radius: 4px; font-size: 10.5px; line-height: 17px; }
.kind.brand { background: var(--jc-brand-50); color: var(--jc-brand); }
.kind.up { background: var(--jc-up-bg); color: var(--jc-up); }
.kind.info { background: var(--jc-info-bg); color: var(--jc-info); }
.msg { color: var(--jc-ink-3); font-size: 12px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.right-meta { display: flex; align-items: center; gap: 10px; line-height: 20px; white-space: nowrap; }
.dur { color: var(--jc-ink-4); font-size: 11px; }
.st { min-width: 3em; color: var(--jc-ink-3); font-size: 11.5px; text-align: right; }
.pending .st,.failed .st { color: var(--jc-warn); }
.running .st { color: var(--jc-brand); }
@container (max-width: 420px) {
  .proc-bd { padding: 6px 10px 6px 27px; }
  .steps li { gap: 9px; }
  .right-meta { flex-direction: column-reverse; align-items: flex-end; gap: 0; line-height: 19px; }
  .st { min-width: 0; }
  .lbl-row { row-gap: 2px; }
}
.empty, .warn { margin: 6px 0; color: var(--jc-ink-3); font-size: 12px; }
.warn { color: var(--jc-warn); }
@media (prefers-reduced-motion: reduce) { .spin, .proc[data-live=true] .steps li.running .dot { animation: none; } .chev { transition: none; } }
</style>
