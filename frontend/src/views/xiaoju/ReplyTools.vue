<template>
  <div class="reply-tools" aria-label="回复操作">
    <button type="button" :aria-label="copied ? '已复制回复' : '复制回复'" title="复制回复" @click="copy">
      <el-icon><component :is="copied ? Check : CopyDocument" /></el-icon><span>{{ copied ? '已复制' : '复制' }}</span>
    </button>
    <button v-if="complete" type="button" title="在预览栏中阅读回复和图表" aria-label="预览回复" @click="x.previewReply(message)">
      <el-icon><Reading /></el-icon><span>预览</span>
    </button>
    <button v-if="ttsSupported" type="button" :class="{ speaking }" :title="speaking ? '停止朗读' : '朗读本段回复'" :aria-label="speaking ? '停止朗读' : '朗读本段'" :aria-pressed="speaking" @click="toggleSpeak">
      <el-icon><component :is="speaking ? VideoPause : Headset" /></el-icon><span>{{ speaking ? '停止朗读' : '朗读' }}</span>
    </button>
    <button v-if="canSaveWiki" type="button" title="沉淀至知识图谱 Wiki（先编译草稿，经确认后入库）" aria-label="沉淀至知识图谱 Wiki" @click="compileToWiki">
      <el-icon><Collection /></el-icon><span>沉淀至 Wiki</span>
    </button>
    <el-dropdown trigger="click" @command="exportReply">
      <button type="button" aria-label="导出回复" title="导出回复">
        <el-icon><Download /></el-icon><span>导出</span><el-icon :size="11"><ArrowDown /></el-icon>
      </button>
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item v-if="complete" command="docx">Word 文档</el-dropdown-item>
          <el-dropdown-item v-if="complete && task.artifacts?.length" command="xlsx">Excel 图表数据</el-dropdown-item>
          <el-dropdown-item command="md">Markdown 文档</el-dropdown-item>
          <el-dropdown-item command="html">可打印网页</el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>
    <button v-if="message.task_id && !task" type="button" title="查看工作过程" aria-label="查看工作过程" @click="x.loadTask(message.task_id)">
      <el-icon><Clock /></el-icon><span>过程与文件</span>
    </button>
    <button v-if="last && x.lastInstruction && !x.busy && !x.input && !x.attachments.length && !task?.business_actions?.length && ['failed','cancelled'].includes(task?.state)" type="button" title="重试" aria-label="重试" @click="retry">
      <el-icon><RefreshRight /></el-icon><span>重试</span>
    </button>
    <small v-if="task?.metrics?.model" :title="details">{{ model }}</small>
  </div>
  <div v-if="last && complete && !x.busy && !x.attachments.length && !x.input" class="continue">
    <button v-for="option in nextSteps" :key="option.title" type="button" @click="draft(option.prompt)">
      {{ option.title }}<el-icon><TopRight /></el-icon>
    </button>
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, ref } from 'vue'
import { ArrowDown, Check, Clock, Collection, CopyDocument, Download, Headset, Reading, RefreshRight, TopRight, VideoPause } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { webSources } from './webSources'
import { artifactTable, plainSpeechText, reportMarkdown, richText } from '@/utils/richText'

const props = defineProps({ message: Object, last: Boolean })
const emit = defineEmits(['focus-input'])
const x = inject('xiaoju')
const task = computed(() => x.taskFor(props.message))
const complete = computed(() => ['succeeded','partial'].includes(task.value?.state) && !!task.value.session_id)
const canSaveWiki = computed(() => Boolean(x?.openWikiCompile) && Boolean((task.value?.message || props.message?.text || '').trim()))
const ttsSupported = typeof window !== 'undefined' && 'speechSynthesis' in window && typeof window.SpeechSynthesisUtterance !== 'undefined'
const speaking = ref(false)
let activeUtterance = null

function stopSpeak() {
  if (!ttsSupported) return
  try {
    if (activeUtterance) {
      activeUtterance.onend = null
      activeUtterance.onerror = null
      activeUtterance = null
    }
    window.speechSynthesis.cancel()
  } catch { /* ignore */ }
  speaking.value = false
}

function toggleSpeak() {
  if (!ttsSupported) return
  if (speaking.value) {
    stopSpeak()
    return
  }
  const raw = task.value?.message || props.message?.text || ''
  const clean = plainSpeechText(raw)
  if (!clean) {
    ElMessage.info('本段没有可朗读的文字内容')
    return
  }
  try {
    window.speechSynthesis.cancel()
    const utter = new window.SpeechSynthesisUtterance(clean.slice(0, 4000))
    utter.lang = 'zh-CN'
    utter.rate = 1.05
    const voices = window.speechSynthesis.getVoices?.() || []
    const zhVoice = voices.find(v => /zh[-_]?cn/i.test(v.lang)) || voices.find(v => /^zh/i.test(v.lang))
    if (zhVoice) utter.voice = zhVoice
    utter.onend = () => { if (activeUtterance === utter) { speaking.value = false; activeUtterance = null } }
    utter.onerror = () => { if (activeUtterance === utter) { speaking.value = false; activeUtterance = null } }
    activeUtterance = utter
    speaking.value = true
    window.speechSynthesis.speak(utter)
  } catch {
    speaking.value = false
    ElMessage.warning('当前浏览器暂无法播放语音朗读')
  }
}

function compileToWiki() {
  const body = reportMarkdown(task.value?.message || props.message?.text || '', task.value?.artifacts)
  const headingMatch = String(body || '').match(/^#\s+(.+)$/m)
  const fallbackTitle = (x.conversations?.find?.(c => c.id === x.sessionId)?.title) || '小聚工作沉淀'
  x.openWikiCompile({
    title: headingMatch ? headingMatch[1].trim() : fallbackTitle,
    content: body,
    sourceType: 'reply',
    taskId: task.value?.id || props.message?.task_id || null,
    sessionId: x.sessionId || null,
  })
}
const model = computed(() => x.catalog.runtime?.model_catalog?.find(m => m.id === task.value.metrics.model)?.name || task.value.metrics.model)
const details = computed(() => {
  const m = task.value?.metrics || {}
  return [m.model, m.latency_ms && (m.latency_ms / 1000).toFixed(1) + ' 秒', m.output_tokens && m.output_tokens + ' tokens'].filter(Boolean).join(' · ')
})
const nextSteps = computed(() => {
  if (task.value?.state === 'partial') return [{ title: '核对未完成项', prompt: '先核对刚才的回执，列出已完成和未完成的部分及下一步，不重复提交。' }]
  if (task.value?.artifacts?.length || task.value?.business_results?.length) return [
    { title: '核对数据来源', prompt: '请重新核对上述统计依据，逐项注明来源、时间范围、筛选条件和未覆盖的记录。' },
    { title: '提炼汇报要点', prompt: '将上面的结果整理成一份 Word 汇报稿，保留关键数字、风险和下一步行动。' },
  ]
  return [{ title: '整理为行动清单', prompt: '将上面的内容整理成按优先级排序的行动清单，标注待确认的负责人和时间。只生成草稿。' }]
})
function draft(text) { x.input = text; emit('focus-input') }
function retry() {
  const user = x.messages.find(m => m.role === 'user' && m.task_id === props.message.task_id)
  x.ask(user?.text || x.lastInstruction, true)
}
const sources = computed(() => webSources(task.value?.web_sources ?? props.message.web_sources))
function appendSources(text, markdown = false) {
  if (!sources.value.length) return text
  const rows = sources.value.map(s => {
    const name = s.title + (s.date ? ' · ' + s.date : '')
    const safeName = markdown ? name.replace(/([\\[\]*_<>])/g, '\\$1') : name
    return s.number + '. ' + safeName + ' ' + (markdown ? '<' + s.url + '>' : s.url)
  })
  return text + '\n\n' + (markdown ? '## ' : '') + '资料来源\n\n' + rows.join('\n')
}
const copied = ref(false)
let timer
async function copy() {
  try {
    await navigator.clipboard.writeText(appendSources(task.value?.message || props.message.text))
    copied.value = true
    clearTimeout(timer)
    timer = setTimeout(() => { copied.value = false }, 1600)
  } catch { ElMessage.warning('复制失败，请选中文字后复制。') }
}
onBeforeUnmount(() => { clearTimeout(timer); if (speaking.value) stopSpeak() })
function exportReply(format) {
  if (['docx','xlsx'].includes(format)) return x.downloadReport(task.value, format)
  let body = task.value?.message || props.message.text || ''
  if (format === 'md') body = appendSources(reportMarkdown(body, task.value?.artifacts), true)
  if (format === 'html') {
    const content = document.createElement('section')
    content.innerHTML = richText(body)
    content.querySelectorAll('button,.md-table-bar').forEach(el => el.remove())
    for (const art of task.value?.artifacts || []) {
      const heading = document.createElement('h2')
      heading.textContent = art.title
      content.append(heading)
      for (const label of [art.subtitle, ...(art.kpis || []).map(k => k.label + ' · ' + k.value)]) {
        if (!label) continue
        const note = document.createElement('p')
        note.textContent = label
        content.append(note)
      }
      const table = document.createElement('table')
      const { header: head, rows } = artifactTable(art)
      for (const [i, values] of [head, ...rows].entries()) {
        const row = (i ? table.tBodies[0] || table.createTBody() : table.createTHead()).insertRow()
        for (const v of values) {
          const cell = document.createElement(i ? 'td' : 'th')
          cell.textContent = v ?? ''
          row.append(cell)
        }
      }
      content.append(table)
    }
    if (sources.value.length) {
      const heading = document.createElement('h2')
      heading.textContent = '资料来源'
      content.append(heading)
      for (const source of sources.value) {
        const p = document.createElement('p')
        const link = document.createElement('a')
        link.href = source.url
        link.rel = 'noopener noreferrer'
        link.target = '_blank'
        link.textContent = [source.title, source.date, source.url].filter(Boolean).join(' · ')
        p.append(source.number + '. ', link)
        content.append(p)
      }
    }
    body = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>小聚工作报告</title>' +
      '<style>@page{margin:14mm}thead{display:table-header-group}tr{break-inside:avoid}h1,h2,h3{break-after:avoid}body{font:15px/1.75 system-ui,sans-serif;color:#253144;max-width:920px;margin:40px auto;padding:0 22px;overflow-wrap:anywhere}h1,h2,h3{color:#1b3275}table{border-collapse:collapse;font-size:13px;width:100%;table-layout:fixed}th,td{padding:8px;border:1px solid #dde3ed}th,pre,blockquote{background:#f2f5fa}pre{white-space:pre-wrap}blockquote,pre{padding:14px}small{color:#61728b}</style></head>' +
      '<body><small>聚成数智　/　小聚</small>' + content.innerHTML + '</body></html>'
  }
  const url = URL.createObjectURL(new Blob([body], { type: (format === 'html' ? 'text/html' : 'text/markdown') + ';charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = '小聚工作报告.' + format
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}
</script>

<style scoped>
.reply-tools,.continue { display: flex; align-items: center; flex-wrap: wrap; gap: 3px; margin: 13px 0 0 -6px; }
button { display: inline-flex; align-items: center; gap: 5px; background: none; padding: 6px 7px; border: 0; border-radius: 7px; color: #677285; font: inherit; font-size: 12px; line-height: 16px; cursor: pointer; }
button:hover { color: var(--jc-brand); background: #f0f4fa; }
button.speaking { color: var(--jc-brand); background: var(--jc-brand-50); font-weight: 500; }
button > .el-icon:first-child { font-size: 15px; }
small { overflow-wrap: anywhere; margin-left: auto; font-size: 11px; color: #758297; }
.continue { margin: 10px 0 0; gap: 8px; }
.continue button { padding: 6px 10px; color: var(--jc-brand); border: 1px solid #dfe5ef; border-radius: 9px; }
@media (max-width:640px) { small { display: none; } }
</style>
