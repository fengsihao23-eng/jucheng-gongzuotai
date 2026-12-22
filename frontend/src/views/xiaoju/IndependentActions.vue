<template>
  <div class="independent-actions" role="group" aria-label="通用办公">
    <button v-for="item in prompts" :key="item.title" type="button" :disabled="x.busy"
      @click="choose(item)">
      <el-icon><component :is="item.icon" /></el-icon>{{ item.title }}
    </button>
  </div>
</template>

<script setup>
import { inject } from 'vue'
import { officePrompts as prompts, officeSubject } from './quickActions'

const x = inject('xiaoju')
const emit = defineEmits(['focus-input'])

function choose(item) {
  // 只替换上一次填入的提示语，保留用户在输入框中补充的正文。
  const content = officeSubject(x.input)
  x.input = item.text + (content && !item.text.endsWith('：') ? '\n' : '') + content
  x.webSearch = Boolean(item.web)
  x.businessEnabled = false
  emit('focus-input')
}
</script>

<style scoped>
.independent-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 15px 0 0; }
button {
  display: inline-flex; gap: 6px; align-items: center; justify-content: center; min-height: 34px;
  padding: 5px 14px; font: inherit; font-size: 13px; color: var(--jc-ink-2); cursor: pointer;
  background: #fff; border: 1px solid var(--jc-line); border-radius: 18px;
}
button:hover, button:focus-visible { color: var(--jc-brand); background: #f3f6fc; border-color: #bdcbe6; }
button:disabled { opacity: .55; cursor: not-allowed; }
.el-icon { color: var(--jc-brand); font-size: 15px; }
@media(max-width: 500px) {
  .independent-actions { gap: 6px; }
  button { padding-inline: 10px; font-size: 12px; gap: 4px; }
}
</style>
