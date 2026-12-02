<template>
  <el-tooltip v-model:visible="visible" :disabled="!truncated" :content="name"
    :trigger="['hover', 'focus']" effect="light" placement="bottom-start" :offset="6"
    popper-class="collection-contract-tooltip" :show-after="180" :enterable="false" :persistent="false">
    <button ref="link" type="button" class="contract-name jc-ellipsis" aria-haspopup="dialog"
      @click.stop="visible = false; emit('open')">{{ name }}</button>
  </el-tooltip>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({ name: { type: String, required: true } })
const emit = defineEmits(['open'])
const link = ref(null), truncated = ref(false), visible = ref(false)
let resizeObserver

function measure() {
  truncated.value = !!link.value && link.value.scrollWidth > link.value.clientWidth
}

onMounted(() => {
  measure()
  resizeObserver = new ResizeObserver(measure)
  resizeObserver.observe(link.value)
})
watch(() => props.name, measure, { flush: 'post' })
onBeforeUnmount(() => resizeObserver?.disconnect())
</script>

<style scoped>
.contract-name {
  display: block;
  width: 100%;
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  font-weight: 600;
  color: var(--jc-brand);
  text-align: left;
  cursor: pointer;
}
.contract-name:hover { text-decoration: underline; }
:global(.collection-contract-tooltip.el-popper) {
  max-width: min(360px, calc(100vw - 28px));
  padding: 8px 11px;
  color: var(--jc-ink);
  border-color: var(--jc-line);
  box-shadow: var(--jc-shadow-pop);
  line-height: 1.55;
  overflow-wrap: anywhere;
}
</style>
