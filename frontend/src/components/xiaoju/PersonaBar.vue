<!-- U15 · 岗位专家角色切换栏：使用 data-mode 隔离父级 scoped 样式，欢迎态默认单行轻盈横滑，可按需展开全部 -->
<template>
  <section v-if="personas.length" class="xj-persona-bar" :data-mode="mode" aria-label="岗位专家角色">
    <div class="pb-row">
      <span class="pb-label" title="按场景切换岗位专家，自动匹配思考深度与业务能力">专家</span>
      <div class="pb-track" :class="{ expanded: mode === 'hero' && expanded }" role="radiogroup" aria-label="选择岗位专家">
        <button
          v-for="p in personas"
          :key="p.id"
          type="button"
          role="radio"
          class="pb-pill"
          :class="{ active: modelValue === p.id }"
          :aria-checked="modelValue === p.id"
          :disabled="disabled"
          :title="p.description ? `${p.name}：${p.description}` : p.name"
          @click="pick(modelValue === p.id ? null : p)"
        >
          <span class="pb-name">{{ p.name }}</span>
        </button>
      </div>
      <button
        v-if="mode === 'hero' && personas.length > 4"
        type="button"
        class="pb-more"
        :aria-expanded="expanded"
        @click="expanded = !expanded"
      >
        {{ expanded ? '收起' : `全部 ${personas.length}` }}
        <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
          <path d="M4.5 6.5L8 10l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

    <!-- 欢迎态选中专家时，平滑展开该专家说明与一键示例指令 -->
    <div v-if="mode === 'hero' && activePersona" class="pb-active-card">
      <div class="pb-active-hd">
        <span class="pb-active-name">{{ activePersona.name }}</span>
        <span v-if="activePersona.description" class="pb-active-desc">{{ activePersona.description }}</span>
        <button type="button" class="pb-clear" @click="pick(null)">恢复默认</button>
      </div>
      <div v-if="activePersona.examples?.length" class="pb-examples">
        <button
          v-for="ex in activePersona.examples.slice(0, 3)"
          :key="ex"
          type="button"
          class="ex-chip"
          :disabled="disabled"
          @click="$emit('pick-example', ex, activePersona)"
        >
          {{ ex }}<span aria-hidden="true"> →</span>
        </button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useXiaojuPersonas } from '@/composables/useXiaojuPersonas'

const props = defineProps({
  modelValue: { type: String, default: '' },
  mode: { type: String, default: 'hero' }, // 'hero' | 'compact'
  disabled: Boolean,
})
const emit = defineEmits(['update:modelValue', 'select', 'pick-example'])

const { personas, fetchPersonas } = useXiaojuPersonas()
const expanded = ref(false)

const activePersona = computed(() => personas.value.find(p => p.id === props.modelValue) || null)

function pick(persona) {
  if (props.disabled) return
  emit('update:modelValue', persona ? persona.id : '')
  emit('select', persona)
}

onMounted(() => {
  fetchPersonas()
})
</script>

<style scoped>
/* 根节点使用 data-mode 与专属前缀类名，彻底杜绝匹配父组件 scoped 样式（如 .hero） */
.xj-persona-bar {
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
}
.xj-persona-bar[data-mode="hero"] {
  margin: 14px 0 0;
}
.xj-persona-bar[data-mode="compact"] {
  padding: 6px 20px;
  border-bottom: 1px solid var(--jc-line-2);
  background: #fbfbfc;
}

.pb-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.xj-persona-bar[data-mode="hero"] .pb-row:has(.pb-track.expanded) {
  align-items: flex-start;
}

.pb-label {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 500;
  color: var(--jc-ink-3);
  line-height: 28px;
  white-space: nowrap;
}

.pb-track {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  flex-wrap: nowrap;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
  padding: 1px 0;
}
.pb-track::-webkit-scrollbar { display: none; }
.pb-track.expanded {
  flex-wrap: wrap;
  overflow-x: visible;
}

.pb-pill {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 28px;
  padding: 0 11px;
  border: 1px solid var(--jc-line-2);
  border-radius: 999px;
  background: #f7f8fb;
  color: var(--jc-ink-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color .14s, background .14s, color .14s;
}
.xj-persona-bar[data-mode="compact"] .pb-pill {
  height: 25px;
  padding: 0 10px;
  font-size: 11.5px;
  background: #fff;
}
.pb-pill:hover:not(:disabled) {
  border-color: #bdcbe6;
  background: #f0f4fc;
  color: var(--jc-brand);
}
.pb-pill.active {
  border-color: var(--jc-brand);
  background: var(--jc-brand);
  color: #fff;
  font-weight: 500;
}
.pb-pill:disabled { opacity: .5; cursor: not-allowed; }

.pb-more {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 28px;
  padding: 0 8px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  white-space: nowrap;
}
.pb-more:hover {
  background: #eef2f8;
  color: var(--jc-brand);
}
.pb-more svg { transition: transform .15s ease; }
.pb-more[aria-expanded="true"] svg { transform: rotate(180deg); }

.pb-active-card {
  margin-top: 10px;
  padding: 10px 13px;
  border: 1px solid #dbe4f4;
  border-radius: 12px;
  background: #f6f9ff;
}
.pb-active-hd {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
}
.pb-active-name {
  font-weight: 600;
  color: var(--jc-brand);
}
.pb-active-desc {
  flex: 1;
  min-width: 140px;
  color: var(--jc-ink-2);
}
.pb-clear {
  border: 0;
  background: none;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
  padding: 2px 4px;
}
.pb-clear:hover { color: var(--jc-brand); }

.pb-examples {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.ex-chip {
  padding: 4px 10px;
  border: 1px solid #d5e0f4;
  border-radius: 8px;
  background: #fff;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-align: left;
  transition: background .14s, border-color .14s;
}
.ex-chip:hover:not(:disabled) {
  background: var(--jc-brand-50);
  border-color: var(--jc-brand);
}
.ex-chip:disabled { opacity: .5; cursor: not-allowed; }

@media (max-width: 640px) {
  .xj-persona-bar[data-mode="compact"] { padding: 6px 10px; }
  .pb-label { display: none; }
}
</style>
