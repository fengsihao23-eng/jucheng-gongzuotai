<template>
  <el-drawer :model-value="Boolean(order)" title="工单详情" size="min(530px, 100vw)" class="technical-order-drawer"
             append-to-body destroy-on-close @close="emit('close')">
    <article v-if="order" class="ticket-drawer">
      <header class="ticket-hero">
        <div class="ticket-topline">
          <span class="ticket-id jc-num">{{ order.sp_no }}</span>
          <el-tag :type="orderStatuses[order.stage].tone" size="small">{{ orderStatuses[order.stage].label }}</el-tag>
        </div>
        <h2 v-record-delete="removal" :tabindex="removal ? 0 : undefined">{{ order.subject }}</h2>
        <span class="ticket-project">{{ order.project || order.project_category }}</span>
      </header>

      <dl class="ticket-facts">
        <div><dt>负责人</dt><dd>{{ order.owner_name }}</dd></div>
        <div v-if="showSubmitter"><dt>提单人</dt><dd>{{ order.submitter_name || '待核对' }}</dd></div>
        <div><dt>项目类别</dt><dd>{{ order.project_category }}</dd></div>
        <div><dt>售后内容</dt><dd>{{ order.service_content }}</dd></div>
        <div v-if="order.urgency"><dt>紧急程度</dt><dd>{{ order.urgency }}</dd></div>
        <div v-if="order.expected_completion"><dt>期望完成时间</dt><dd>{{ order.expected_completion }}</dd></div>
      </dl>

      <section class="ticket-flow" aria-labelledby="ticket-flow-title">
        <h3 id="ticket-flow-title">处理时间线</h3>
        <ol>
          <li v-for="step in timeline" :key="step.title" :class="{ recorded: step.time }">
            <div class="flow-main">
              <b>{{ step.title }}</b>
              <time v-if="step.time" class="jc-num" :datetime="step.time">{{ fullOrderTime(step.time) }}</time>
              <span v-else class="jc-muted">暂无时间记录</span>
            </div>
            <div v-if="step.person || step.timing || step.due" class="flow-facts">
              <span v-if="step.person">{{ step.person }}</span>
              <span v-if="step.timing" class="timing" :class="step.timing">{{ timingLabels[step.timing] }}</span>
              <span v-if="step.due">时限 {{ fullOrderTime(step.due) }}</span>
            </div>
          </li>
        </ol>
      </section>

      <section v-if="order.remarks" class="ticket-notes" aria-labelledby="ticket-notes-title">
        <h3 id="ticket-notes-title">备注</h3>
        <p>{{ order.remarks }}</p>
      </section>
    </article>
  </el-drawer>
</template>

<script setup>
import { computed } from 'vue'
import { fullOrderTime, orderStatuses } from '@/utils/technicalOrders'

const props = defineProps({ order: Object, removal: Object, showSubmitter: Boolean })
const emit = defineEmits(['close'])
const timingLabels = { on_time: '按时', late: '超时', overdue: '已超时', pending: '计时中', not_started: '等待接单', unknown: '待核对' }
const timeline = computed(() => {
  const row = props.order
  if (!row) return []
  return [
    { title: '提交工单', time: row.submitted_at },
    ...(row.transferred_at ? [{ title: '流程转交', time: row.transferred_at }] : []),
    { title: '接单', time: row.accepted_at, person: row.accepted_by, due: row.response_due, timing: row.response },
    { title: '完成工单', time: row.completed_at, person: row.completed_by, due: row.completion_due, timing: row.completion },
  ]
})
</script>

<style scoped>
.ticket-drawer { display: grid; gap: 19px; }
.ticket-hero { border: 1px solid #e0e5f1; border-radius: 10px; padding: 15px; background: #f6f8fd; }
.ticket-topline { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; justify-content: space-between; }
.ticket-id { color: #536583; font-size: 12px; overflow-wrap: anywhere; }
.ticket-hero h2 { margin: 9px 0 5px; font-size: 20px; line-height: 1.45; overflow-wrap: anywhere; }
.ticket-project { color: var(--jc-ink-2); font-size: 13px; }
.ticket-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin: 0; }
.ticket-facts div { background: var(--jc-surface-2); border-radius: 8px; padding: 10px 12px; }
.ticket-facts dt { color: var(--jc-ink-3); font-size: 12px; }
.ticket-facts dd { margin: 4px 0 0; color: var(--jc-ink); overflow-wrap: anywhere; }
.ticket-flow h3, .ticket-notes h3 { margin: 0 0 11px; font-size: 15px; }
.ticket-flow ol { margin: 0; padding: 0 0 0 7px; list-style: none; }
.ticket-flow li { position: relative; margin: 0; padding: 0 0 17px 18px; border-left: 1px solid #dce2ef; }
.ticket-flow li:last-child { border-color: transparent; padding-bottom: 0; }
.ticket-flow li::before { content: ''; position: absolute; left: -5px; top: 5px; width: 9px; height: 9px; border-radius: 50%; background: #dce2ef; }
.ticket-flow li.recorded::before { background: #4f70a6; }
.flow-main, .flow-facts { display: flex; flex-wrap: wrap; align-items: baseline; gap: 3px 10px; }
.flow-main { justify-content: space-between; }
.flow-main b { font-weight: 650; }
.flow-main time, .flow-main span, .flow-facts { font-size: 12px; }
.flow-main time { color: var(--jc-ink-2); }
.flow-facts { margin-top: 4px; color: var(--jc-ink-3); }
.timing.on_time { color: var(--jc-up); }
.timing.late, .timing.overdue { color: var(--jc-down); }
.ticket-notes p { color: var(--jc-ink-2); margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
