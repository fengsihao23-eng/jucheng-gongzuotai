<!-- 复合工作流 Plan Checklist：呈现多步业务规划与确认单断点进度 -->
<template>
  <section v-if="steps.length" class="plan-card" :data-compact="compact || undefined" :data-collapsed="collapsed || undefined" aria-label="执行计划进度">
    <header class="plan-hd" @click="collapsed = !collapsed">
      <div class="plan-hd-left">
        <span class="plan-tag">执行计划</span>
        <strong class="plan-title">{{ planTitle }}</strong>
      </div>
      <div class="plan-hd-right">
        <span v-if="awaitingCount" class="plan-badge warn">待你确认 {{ awaitingCount }} 项</span>
        <span class="plan-count jc-num">{{ doneCount }} / {{ steps.length }} 步 · {{ percent }}%</span>
        <button type="button" class="plan-toggle" :aria-expanded="!collapsed" :aria-label="collapsed ? '展开执行计划' : '收起执行计划'">
          <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
            <path d="M4.5 6.5L8 10l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </header>

    <div class="plan-bar" role="progressbar" :aria-valuenow="percent" aria-valuemin="0" aria-valuemax="100">
      <i :style="{ width: percent + '%' }" :class="barTone" />
    </div>

    <ol v-show="!collapsed" class="plan-steps">
      <li v-for="(s, idx) in normalizedSteps" :key="s.id || idx" class="plan-step" :class="s.normStatus">
        <span class="step-ic" :title="s.statusLabel" aria-hidden="true">
          <!-- 已完成：绿勾 -->
          <svg v-if="s.normStatus === 'done'" viewBox="0 0 16 16" width="14" height="14">
            <circle cx="8" cy="8" r="7" fill="currentColor" opacity=".15" />
            <path d="M4.6 8.3l2.3 2.3 4.6-5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <!-- 执行中：蓝动效 -->
          <span v-else-if="s.normStatus === 'running'" class="step-pulse" />
          <!-- 等待本人确认：琥珀标 -->
          <svg v-else-if="s.normStatus === 'confirm'" viewBox="0 0 16 16" width="14" height="14">
            <circle cx="8" cy="8" r="7" fill="currentColor" opacity=".18" />
            <path d="M8 4.4v4.3M8 11.3v.3" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" />
          </svg>
          <!-- 失败：红叉 -->
          <svg v-else-if="s.normStatus === 'failed'" viewBox="0 0 16 16" width="14" height="14">
            <circle cx="8" cy="8" r="7" fill="currentColor" opacity=".15" />
            <path d="M5.4 5.4l5.2 5.2M10.6 5.4l-5.2 5.2" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" />
          </svg>
          <!-- 待执行：灰点 -->
          <span v-else class="step-dot" />
        </span>

        <div class="step-main">
          <div class="step-row">
            <span class="step-idx jc-num">{{ idx + 1 }}.</span>
            <span class="step-name">{{ s.title }}</span>
            <span v-if="s.normStatus === 'confirm'" class="step-pill confirm">等待本人确认</span>
            <span v-else-if="s.normStatus === 'running'" class="step-pill running">执行中</span>
            <span v-else-if="s.normStatus === 'failed'" class="step-pill failed">失败</span>
            <span v-else-if="s.requiresConfirmation && s.normStatus === 'pending'" class="step-pill hint">需确认</span>
          </div>
          <p v-if="s.detail" class="step-detail">{{ s.detail }}</p>
        </div>
      </li>
    </ol>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  plan: { type: Object, default: null },
  taskState: { type: String, default: '' },
  live: Boolean,
  compact: Boolean,
})

const steps = computed(() => Array.isArray(props.plan?.steps) ? props.plan.steps : [])
const planTitle = computed(() => props.plan?.title || props.plan?.goal || props.plan?.summary || '多步业务执行清单')

function normalizeStatus(step) {
  const raw = String(step?.status || step?.state || 'pending').toLowerCase()
  if (['completed', 'succeeded', 'done', 'ok', 'finished'].includes(raw)) return 'done'
  if (['awaiting_confirmation', 'waiting_confirmation', 'needs_confirmation', 'confirm', 'waiting_approval'].includes(raw)) return 'confirm'
  if (['running', 'in_progress', 'active', 'executing'].includes(raw)) return 'running'
  if (['failed', 'error', 'rejected', 'cancelled', 'aborted'].includes(raw)) return 'failed'
  return 'pending'
}

const STATUS_LABEL = {
  done: '已完成',
  running: '执行中',
  confirm: '等待本人确认',
  failed: '失败',
  pending: '待执行',
}

const normalizedSteps = computed(() => steps.value.map((step, i) => {
  const normStatus = normalizeStatus(step)
  return {
    id: step?.id || `step-${i}`,
    title: step?.title || step?.label || step?.name || `步骤 ${i + 1}`,
    detail: step?.description || step?.detail || step?.summary || step?.note || '',
    requiresConfirmation: Boolean(step?.requires_confirmation || step?.needs_confirmation),
    normStatus,
    statusLabel: STATUS_LABEL[normStatus],
  }
}))

const doneCount = computed(() => normalizedSteps.value.filter(s => s.normStatus === 'done').length)
const awaitingCount = computed(() => normalizedSteps.value.filter(s => s.normStatus === 'confirm').length)
const failedCount = computed(() => normalizedSteps.value.filter(s => s.normStatus === 'failed').length)

const percent = computed(() => {
  if (!steps.value.length) return 0
  if (typeof props.plan?.progress?.pct === 'number' && Number.isFinite(props.plan.progress.pct)) {
    return Math.max(0, Math.min(100, Math.round(props.plan.progress.pct)))
  }
  if (typeof props.plan?.progress === 'number' && Number.isFinite(props.plan.progress)) {
    const p = props.plan.progress <= 1 ? props.plan.progress * 100 : props.plan.progress
    return Math.max(0, Math.min(100, Math.round(p)))
  }
  return Math.round((doneCount.value / steps.value.length) * 100)
})

const barTone = computed(() => {
  if (failedCount.value) return 'down'
  if (awaitingCount.value) return 'warn'
  if (doneCount.value === steps.value.length && steps.value.length > 0) return 'up'
  return 'brand'
})

// 全部完成且不再活跃时默认折叠，存在确认断点或执行中则自动展开
const collapsed = ref(false)
watch(
  () => [props.live, awaitingCount.value, doneCount.value, steps.value.length],
  ([isLive, waiting, done, total]) => {
    if (isLive || waiting > 0) collapsed.value = false
    else if (total > 0 && done === total) collapsed.value = true
  },
  { immediate: true },
)
</script>

<style scoped>
.plan-card {
  margin: 8px 0 12px;
  border: 1px solid var(--jc-line);
  border-radius: 11px;
  background: var(--jc-surface);
  overflow: hidden;
  font-size: 12.5px;
}
.plan-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  background: var(--jc-surface-2);
  cursor: pointer;
  user-select: none;
}
.plan-hd-left {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex: 1;
}
.plan-tag {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  font-size: 10.5px;
  font-weight: 600;
}
.plan-title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  font-weight: 600;
  color: var(--jc-ink);
}
.plan-hd-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.plan-badge.warn {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--jc-warn-bg);
  color: var(--jc-warn);
  font-size: 11px;
  font-weight: 500;
}
.plan-count {
  font-size: 11.5px;
  color: var(--jc-ink-3);
}
.plan-toggle {
  display: grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--jc-ink-3);
  cursor: pointer;
}
.plan-toggle svg { transition: transform .16s ease; }
.plan-card[data-collapsed="true"] .plan-toggle svg { transform: rotate(-90deg); }

.plan-bar {
  height: 3px;
  background: var(--jc-line-2);
  overflow: hidden;
}
.plan-bar i {
  display: block;
  height: 100%;
  transition: width .35s ease;
}
.plan-bar i.brand { background: var(--jc-brand); }
.plan-bar i.up { background: var(--jc-up); }
.plan-bar i.warn { background: var(--jc-warn); }
.plan-bar i.down { background: var(--jc-down); }

.plan-steps {
  list-style: none;
  margin: 0;
  padding: 6px 12px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.plan-step {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 5px 8px;
  border-radius: 8px;
  transition: background .14s;
}
.plan-step.confirm { background: #fdf8ee; }
.plan-step.running { background: #f3f6fc; }
.plan-step.failed { background: #fcf3f2; }

.step-ic {
  flex-shrink: 0;
  display: grid;
  place-items: center;
  width: 18px;
  height: 18px;
  margin-top: 1px;
}
.plan-step.done .step-ic { color: var(--jc-up); }
.plan-step.confirm .step-ic { color: var(--jc-warn); }
.plan-step.failed .step-ic { color: var(--jc-down); }

.step-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--jc-ink-4);
}
.step-pulse {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--jc-brand);
  box-shadow: 0 0 0 3px rgba(27, 50, 117, .16);
  animation: plan-pulse 1.2s ease-in-out infinite;
}
@keyframes plan-pulse {
  0%, 100% { transform: scale(.9); opacity: .7; }
  50% { transform: scale(1.15); opacity: 1; }
}

.step-main { flex: 1; min-width: 0; }
.step-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  line-height: 1.45;
}
.step-idx { color: var(--jc-ink-3); font-size: 11.5px; }
.step-name { color: var(--jc-ink); font-weight: 500; overflow-wrap: anywhere; }
.plan-step.done .step-name { color: var(--jc-ink-2); }
.plan-step.pending .step-name { color: var(--jc-ink-3); font-weight: 400; }

.step-pill {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 18px;
  font-weight: 500;
}
.step-pill.confirm { background: var(--jc-warn-bg); color: var(--jc-warn); }
.step-pill.running { background: var(--jc-brand-50); color: var(--jc-brand); }
.step-pill.failed { background: var(--jc-down-bg); color: var(--jc-down); }
.step-pill.hint { background: var(--jc-surface-2); color: var(--jc-ink-3); border: 1px solid var(--jc-line); }

.step-detail {
  margin: 2px 0 0;
  color: var(--jc-ink-3);
  font-size: 11.5px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.plan-card[data-compact="true"] .plan-hd { padding: 7px 10px; }
.plan-card[data-compact="true"] .plan-steps { padding: 5px 10px 8px; }

@media (prefers-reduced-motion: reduce) {
  .step-pulse { animation: none; }
  .plan-bar i, .plan-toggle svg { transition: none; }
}
</style>
