<!-- 实时流式深度思考过程：思考中自动展开流式滚动，完成后收起为精致胶囊，点击可随时展开查看 -->
<template>
  <div v-if="thinking" class="think-box" :class="{ active, open: shown }">
    <button type="button" class="think-hd" :aria-expanded="shown" @click="toggle">
      <span class="think-ic" aria-hidden="true">
        <span v-if="active" class="pulse-dot" />
        <svg v-else viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="M7.5 14.5h5M8.3 17h3.4M10 3a5 5 0 0 0-3 9c.5.4.8 1 .8 1.6V14h4.4v-.4c0-.6.3-1.2.8-1.6a5 5 0 0 0-3-9z" />
        </svg>
      </span>
      <span class="think-ttl">
        {{ active ? '小聚正在深度思考推演…' : `深度思考过程（${thinking.length} 字）` }}
      </span>
      <svg class="chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
        <path d="M5 6.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
    <div v-show="shown" ref="bodyEl" class="think-bd">{{ thinking }}</div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'

const props = defineProps({
  thinking: { type: String, default: '' },
  active: Boolean,
})

const userOpen = ref(false)
const bodyEl = ref(null)
const shown = computed(() => (props.active ? true : userOpen.value))

function toggle() {
  if (props.active) return
  userOpen.value = !userOpen.value
}

watch(() => props.thinking, () => {
  if (props.active && bodyEl.value) {
    nextTick(() => {
      if (bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight
    })
  }
})
</script>

<style scoped>
.think-box {
  margin: 0 0 14px;
  border: 1px solid color-mix(in srgb, var(--jc-brand) 16%, var(--jc-line));
  border-radius: 12px;
  background: linear-gradient(180deg, color-mix(in srgb, var(--jc-brand-50) 55%, #fff), #fafbfe);
  overflow: hidden;
  transition: border-color .16s ease, box-shadow .16s ease;
}
.think-box.active {
  border-color: color-mix(in srgb, var(--jc-brand) 38%, var(--jc-line));
  box-shadow: 0 2px 12px rgba(27, 50, 117, .07);
}
.think-hd {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 13px;
  border: 0;
  background: transparent;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
}
.think-hd:hover {
  background: rgba(27, 50, 117, .04);
}
.think-ic {
  display: grid;
  place-items: center;
  width: 16px;
  height: 16px;
  flex-shrink: 0;
}
.pulse-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--jc-brand);
  box-shadow: 0 0 0 0 rgba(27, 50, 117, .45);
  animation: think-pulse 1.4s ease-out infinite;
}
@keyframes think-pulse {
  0% { box-shadow: 0 0 0 0 rgba(27, 50, 117, .45); }
  70% { box-shadow: 0 0 0 7px rgba(27, 50, 117, 0); }
  100% { box-shadow: 0 0 0 0 rgba(27, 50, 117, 0); }
}
.think-ttl {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chev {
  flex-shrink: 0;
  color: var(--jc-ink-3);
  transition: transform .16s ease;
}
.think-box.open .chev {
  transform: rotate(180deg);
}
.think-bd {
  max-height: 240px;
  overflow-y: auto;
  padding: 2px 14px 12px 36px;
  border-top: 1px dashed color-mix(in srgb, var(--jc-brand) 14%, var(--jc-line-2));
  color: var(--jc-ink-2);
  font-size: 12.5px;
  line-height: 1.75;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  scrollbar-width: thin;
}
@media (prefers-reduced-motion: reduce) {
  .pulse-dot { animation: none; }
  .chev { transition: none; }
}
</style>
