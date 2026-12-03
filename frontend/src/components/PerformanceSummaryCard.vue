<template>
  <button type="button" class="jc-card performance-summary-card" :class="{ 'is-active': active }">
    <span class="jc-small jc-muted">{{ label }} <b>{{ action }}</b></span>
    <span class="jc-num summary-amount">{{ value }}<small> 元</small></span>
    <span class="jc-muted jc-small">{{ hint }}</span>
  </button>
</template>

<script setup>
defineProps({ label: String, action: String, value: String, hint: String, active: Boolean })
</script>

<style scoped>
.performance-summary-card { display: grid; gap: 9px; text-align: left; padding: 16px 18px; font: inherit; color: var(--jc-ink); cursor: pointer; min-width: 0; }
.performance-summary-card b { margin-left: 8px; font-weight: 400; color: var(--jc-brand); }
.performance-summary-card:hover, .performance-summary-card.is-active { border-color: var(--jc-brand); }
.performance-summary-card.is-active { background: color-mix(in srgb, var(--jc-brand) 4%, var(--jc-surface)); }
.summary-amount { font-size: 27px; font-weight: 600; overflow-wrap: anywhere; }
.summary-amount small { font-size: 13px; font-weight: 400; }
</style>
