<template>
  <section class="choices" aria-label="选择要反馈的任务">
    <div class="hd"><b>选择要反馈的任务</b><small>选择后仍需确认</small></div>
    <button v-for="item in selection.matches" :key="item.id" type="button"
      :disabled="x.busy || !!selecting || !item.can_feedback" @click="choose(item.id)">
      <span><strong>{{ item.title }}</strong><small> #{{ item.id }}</small></span>
      <span class="tag">{{ selecting === item.id ? '正在核对…' : item.can_feedback ? '准备反馈 →' : '当前不可反馈' }}</span>
      <small>{{ item.project_name }} · {{ item.owner_name }} · {{ item.due_date }} 到期</small>
    </button>
    <p v-if="selection.count > selection.matches.length">仅显示前 {{ selection.matches.length }} 项可见匹配，请补充负责人或任务编号以缩小范围。</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>
<script setup>
import { inject, ref } from 'vue'
import api from '@/api/client'
const props = defineProps({ task: Object, selection: Object })
const x = inject('xiaoju')
const selecting = ref(null), error = ref('')
async function choose(id) {
  if (selecting.value || x.busy) return
  selecting.value = id
  error.value = ''
  try {
    const task = await api.post('/assistant/tasks/' + props.task.id + '/choose-feedback', { task_id: id }, { silent: true })
    x.updateTask(task)
  } catch (e) {
    error.value = e.message || '暂时无法准备反馈，请重新核对任务'
    if (e.code === 40901) await x.handleDecision(null, false, props.task.id)
  } finally { selecting.value = null }
}
</script>
<style scoped>
.choices { border: 1px solid #dce3ec; border-radius: 12px; overflow: hidden; font-size: 14px; margin: 15px 0; }
.hd,.choices button { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 13px 16px; }
.hd { background: #f3f6fb; }
.hd small,.tag { margin-left: auto; }
small,.choices p { color: #697586; font-size: 12px; }
.choices p { padding: 0 16px; }
button { width: 100%; font: inherit; text-align: left; border: 0; border-top: 1px solid #e7ebf1; background: white; cursor: pointer; color: inherit; overflow-wrap: anywhere; }
button > small { width: 100%; }
button:disabled { opacity: .55; cursor: default; }
button:not(:disabled):hover { background: #f7f9fd; }
.tag { color: var(--jc-brand); font-size: 13px; }
</style>
