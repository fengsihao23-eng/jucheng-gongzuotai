<template>
  <section class="ub" :class="{ over, busy: disabled }" @dragover.prevent="over = !disabled"
           @dragleave="over = false" @drop.prevent="drop">
    <input ref="input" type="file" multiple :disabled="disabled" :accept="accept" hidden @change="pick" />
    <button v-if="!file" type="button" class="choose" :disabled="disabled" @click="input.click()">
      <strong>{{ title }}</strong>
      <span class="jc-muted jc-small">{{ tip }} · 支持多选</span>
    </button>
    <template v-else>
      <div class="summary" aria-live="polite">
        <span>{{ files.length > 1 ? '按顺序处理 · 剩余 ' + files.length + ' 份' : '已选择 1 份' }}</span>
        <button type="button" :disabled="disabled" @click="input.click()">+ 继续添加</button>
      </div>
      <ol class="queue" aria-label="已选文件">
        <li v-for="(item, i) in files" :key="i" :class="{ current: i === 0 }">
          <small>{{ i === 0 ? '当前' : i + 1 }}</small>
          <span class="jc-ellipsis" :title="item.name">{{ item.name }}</span>
          <span class="size">{{ format(item.size) }}</span>
          <button type="button" :disabled="disabled" :aria-label="'移除 ' + item.name" @click="remove(i)">移除</button>
        </li>
      </ol>
    </template>
  </section>
</template>

<script setup>
import { ref, computed } from 'vue'
import { ElMessage } from 'element-plus'
import { useFileQueue } from '@/composables/useFileQueue'

const props = defineProps({
  accept: { type: String, default: '.xlsx,.xls,.csv' },
  title: { type: String, default: '拖拽文件到此处，或点击选择' },
  tip: { type: String, default: '支持 xlsx / xls / csv' },
  disabled: Boolean,
})
const emit = defineEmits(['change'])
const input = ref()
const over = ref(false)
const { files, current: file, add, remove, reset, advance } = useFileQueue(f => emit('change', f))
function format(bytes) {
  return bytes >= 1024 * 1024 ? (bytes / 1024 / 1024).toFixed(1) + ' MB' : Math.ceil(bytes / 1024) + ' KB'
}
function receive(list) {
  if (props.disabled) return
  const accepted = props.accept.toLowerCase().split(',').map(x => x.trim()).filter(Boolean)
  const files = Array.from(list || [])
  const valid = files.filter(f => !accepted.length || accepted.some(x => x === '*' || x === '*/*' ||
    (x.startsWith('.') ? f.name.toLowerCase().endsWith(x) : x.endsWith('/*') ? f.type.startsWith(x.slice(0, -1)) : f.type === x)))
  if (valid.length < files.length) ElMessage.warning(`已跳过 ${files.length - valid.length} 个不支持的文件，请核对格式`)
  if (valid.length) add(valid)
}
function pick(e) { receive(e.target.files); e.target.value = '' }
function drop(e) { over.value = false; receive(e.dataTransfer.files) }
defineExpose({ reset, advance, files, current: file, count: computed(() => files.value.length) })
</script>

<style scoped>
.ub { border: 1px dashed var(--jc-line); border-radius: var(--jc-radius); background: var(--jc-surface-2); min-width: 0; }
.ub:hover, .ub.over { border-color: var(--jc-brand); }
.ub.busy { opacity: .72; }
button { border: 0; background: transparent; font: inherit; cursor: pointer; color: var(--jc-brand); padding: 5px; }
button:disabled { cursor: default; }
.choose { width: 100%; display: grid; gap: 5px; padding: 22px 12px; text-align: center; }
.choose strong { font-size: 14px; color: var(--jc-ink-2); font-weight: 500; }
.summary { display:flex; justify-content: space-between; flex-wrap:wrap; align-items:center; padding: 6px 12px; font-size: 12px; }
.queue { list-style:none; margin:0; padding:0 8px 8px; max-height:200px; overflow-y:auto; }
li { display:grid; grid-template-columns: 32px minmax(0,1fr) auto auto; align-items:center; gap:8px; padding:4px 7px; border-radius:7px; font-size:13px; text-align:left; }
.current { background: var(--jc-surface,white); box-shadow: inset 0 0 0 1px var(--jc-line); }
small, .size { font-size:11px; color: var(--jc-muted,#64748b); }
.current small { color:var(--jc-brand); font-weight:600; }
@media(max-width:480px) { li { grid-template-columns:28px minmax(0,1fr) auto; gap:4px; } .size {display:none} }
</style>
