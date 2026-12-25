<!-- U15 · 岗位专家角色切换栏：支持欢迎态（hero）与会话顶栏紧凑态（compact） -->
<template>
  <section v-if="personas.length" class="persona-bar" :class="mode" aria-label="岗位专家角色">
    <div class="pb-head" v-if="mode === 'hero'">
      <span class="pb-eyebrow">岗位专家角色</span>
      <span class="pb-hint">{{ activePersona ? activePersona.description : '按场景选择专家，自动匹配思考深度与业务能力' }}</span>
      <button v-if="activePersona" type="button" class="pb-clear" @click="pick(null)">恢复默认</button>
    </div>

    <div class="pb-track" role="radiogroup" aria-label="选择岗位专家">
      <button
        v-for="p in personas"
        :key="p.id"
        type="button"
        role="radio"
        class="pb-pill"
        :class="{ active: modelValue === p.id, recommended: p.recommended }"
        :aria-checked="modelValue === p.id"
        :disabled="disabled"
        :title="p.description || p.name"
        @click="pick(modelValue === p.id ? null : p)"
      >
        <span class="pb-name">{{ p.name }}</span>
        <em v-if="p.badge && mode === 'hero'" class="pb-badge">{{ p.badge }}</em>
      </button>
    </div>

    <!-- 欢迎态选中专家时，展示一键示例指令 -->
    <div v-if="mode === 'hero' && activePersona?.examples?.length" class="pb-examples">
      <span class="ex-lbl">示例指令</span>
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
  </section>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { useXiaojuPersonas } from '@/composables/useXiaojuPersonas'

const props = defineProps({
  modelValue: { type: String, default: '' },
  mode: { type: String, default: 'hero' }, // 'hero' | 'compact'
  disabled: Boolean,
})
const emit = defineEmits(['update:modelValue', 'select', 'pick-example'])

const { personas, fetchPersonas } = useXiaojuPersonas()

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
.persona-bar.hero {
  width: 100%;
  margin: 0 0 14px;
  padding: 11px 13px;
  border: 1px solid var(--jc-line-2);
  border-radius: 14px;
  background: #faf9f6;
}
.pb-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 9px;
  font-size: 12px;
}
.pb-eyebrow {
  font-weight: 600;
  color: var(--jc-brand);
}
.pb-hint {
  flex: 1;
  min-width: 160px;
  color: var(--jc-ink-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pb-clear {
  border: 0;
  background: none;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.pb-clear:hover { color: var(--jc-brand); }

.persona-bar.hero .pb-track {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.persona-bar.compact {
  display: flex;
  align-items: center;
  padding: 6px 20px;
  border-bottom: 1px solid var(--jc-line-2);
  background: #fbfbfc;
  overflow: hidden;
}
.persona-bar.compact .pb-track {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
  width: 100%;
}
.persona-bar.compact .pb-track::-webkit-scrollbar { display: none; }

.pb-pill {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 29px;
  padding: 0 11px;
  border: 1px solid var(--jc-line);
  border-radius: 999px;
  background: var(--jc-surface);
  color: var(--jc-ink-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  transition: border-color .14s, background .14s, color .14s;
}
.persona-bar.compact .pb-pill {
  height: 26px;
  padding: 0 10px;
  font-size: 11.5px;
}
.pb-pill:hover:not(:disabled) {
  border-color: var(--jc-brand);
  color: var(--jc-brand);
}
.pb-pill.active {
  border-color: var(--jc-brand);
  background: var(--jc-brand);
  color: #fff;
  font-weight: 500;
}
.pb-pill:disabled { opacity: .5; cursor: not-allowed; }

.pb-badge {
  font-style: normal;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--jc-warn-bg);
  color: var(--jc-warn);
  font-size: 10px;
  line-height: 16px;
  font-weight: 600;
}
.pb-pill.active .pb-badge {
  background: rgba(255, 255, 255, .22);
  color: #fff;
}

.pb-examples {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--jc-line);
}
.ex-lbl {
  font-size: 11px;
  color: var(--jc-ink-3);
  margin-right: 2px;
}
.ex-chip {
  padding: 4px 10px;
  border: 1px solid var(--jc-brand-100);
  border-radius: 8px;
  background: #fff;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-align: left;
  transition: background .14s;
}
.ex-chip:hover:not(:disabled) { background: var(--jc-brand-50); }
.ex-chip:disabled { opacity: .5; cursor: not-allowed; }

@media (max-width: 640px) {
  .persona-bar.compact { padding: 6px 10px; }
  .pb-hint { display: none; }
}
</style>
