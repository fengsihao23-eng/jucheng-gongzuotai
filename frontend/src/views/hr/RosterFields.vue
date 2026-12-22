<template>
  <div class="roster-fields">
    <label v-for="[key, label] in rosterFields" :key="key">
      <span>{{ label }}</span>
      <input v-model.trim="model[key]" :aria-label="label" autocomplete="off" :maxlength="key === 'leave_reason' ? 250 : 100"
        :disabled="disabled || locked && ['name','employee_no','userid'].includes(key)"
        :placeholder="key.endsWith('_date') ? 'YYYY-MM-DD' : key === 'annual_leave_days' ? '例如 5' : ''" />
    </label>
  </div>
</template>
<script setup>
import { rosterFields } from './roster'
const model = defineModel({ type: Object, required: true })
defineProps({ disabled: Boolean, locked: Boolean })
</script>
<style scoped>
.roster-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%,152px), 1fr)); gap: 12px; padding: 10px 0; }
label { display: grid; gap: 5px; text-align: left; color: #44506a; font-size: 12px; line-height: 1.5; min-width: 0; }
input { width: 100%; min-width: 0; border: 1px solid #d8dfe8; border-radius: 7px; height: 35px; font: inherit; font-size: 14px; color: #1f2f4b; padding: 0 9px; }
input:disabled { background: #f1f4fa; }
input:focus { outline: 2px solid #5077c8; outline-offset: 1px; }
</style>
