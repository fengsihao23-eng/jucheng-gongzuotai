<template>
  <section class="summary-grid" :aria-label="label">
    <component v-for="card in cards" :key="card.label" :is="card.filter ? 'button' : 'article'"
               :type="card.filter ? 'button' : undefined" class="summary-card jc-card" :class="card.tone"
               :aria-label="card.filter ? `查看${card.label} ${card.value} ${card.unit}` : undefined"
               @click="card.filter && emit('inspect', card.filter)">
      <div class="summary-top">
        <span class="summary-icon" aria-hidden="true"><el-icon><component :is="card.icon" /></el-icon></span>
        <el-icon v-if="card.filter" class="summary-arrow" aria-hidden="true"><ArrowRight /></el-icon>
      </div>
      <span class="summary-label">{{ card.label }}</span>
      <div class="summary-value jc-num">{{ card.value }}<small v-if="card.unit">{{ card.unit }}</small></div>
      <span v-if="card.note" class="summary-note">{{ card.note }}</span>
    </component>
  </section>
</template>

<script setup>
import { ArrowRight } from '@element-plus/icons-vue'

defineProps({ cards: { type: Array, required: true }, label: { type: String, required: true } })
const emit = defineEmits(['inspect'])
</script>

<style scoped>
.summary-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; }
.summary-card { display: grid; justify-items: start; align-content: start; text-align: left; color: var(--jc-ink); padding: 15px 17px; min-width: 0; font: inherit; }
button.summary-card { cursor: pointer; }
button.summary-card:hover, button.summary-card:focus-visible { border-color: var(--jc-brand); }
.summary-top { width: 100%; display: flex; justify-content: space-between; align-items: center; }
.summary-icon { width: 33px; height: 33px; border-radius: 8px; display: grid; place-items: center; background: var(--metric-bg); color: var(--metric-ink); font-size: 17px; }
.summary-arrow { color: var(--jc-ink-3); }
.summary-label { margin-top: 11px; color: var(--jc-ink-2); font-size: 13px; font-weight: 600; }
.summary-value { margin-top: 3px; line-height: 1.22; font-size: clamp(25px, 2.6vw, 38px); font-weight: 700; letter-spacing: -.045em; overflow-wrap: anywhere; }
.summary-value small { margin-left: 5px; font-size: 12px; font-weight: 500; color: var(--jc-ink-3); letter-spacing: normal; }
.summary-note { margin-top: 6px; font-size: 12px; color: var(--jc-ink-3); }
.orders-submitted { --metric-bg: #edf1fa; --metric-ink: #294485; }
.orders-completed { --metric-bg: #e8f1eb; --metric-ink: #2d6855; border-color: #c6ddd0; background: #f9fcfa; }
.orders-completed .summary-value { color: #205b48; }
.orders-pending { --metric-bg: #f9efdb; --metric-ink: #8b5c17; }
.orders-response { --metric-bg: #edeff5; --metric-ink: #4f5f7d; }
@media (max-width: 720px) { .summary-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; } }
@media (max-width: 520px) { .summary-card { padding: 12px; } }
</style>
