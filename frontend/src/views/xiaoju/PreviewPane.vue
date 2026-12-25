<template>
  <aside ref="panel" class="preview" :class="{ overlay, wide: x.expanded }" :style="{ '--pane-size': width + '%' }"
    aria-label="文件与预览" @keydown.esc.prevent.stop="x.closePreview()">
    <div v-if="!overlay && !x.expanded" class="handle" role="separator" aria-label="调整预览宽度" aria-orientation="vertical"
      tabindex="0" :aria-valuenow="width" aria-valuemin="34" aria-valuemax="65" @pointerdown="resizeStart"
      @pointermove="resize" @keydown.left.prevent="width = Math.min(65, width + 3)" @keydown.right.prevent="width = Math.max(34, width - 3)" />
    <header>
      <button v-if="file" type="button" class="btn" title="返回文件列表" aria-label="返回文件列表" @click="x.openPreview()">
        <el-icon><ArrowLeft /></el-icon>
      </button>
      <div class="title">
        <strong :title="file?.filename">{{ file?.filename || '本次对话' }}</strong>
        <small v-if="file && file.source === 'artifact'">{{ file.artifact?.type === 'html' ? 'HTML 交互简报' : file.artifact?.type === 'chart' ? '交互式图表' : '数据报表' }}</small>
        <small v-else-if="file && file.source === 'receipt'">业务回执单</small>
        <small v-else-if="file && file.source !== 'reply'">{{ fileType(file.filename) }} · {{ fileSize(result?.size || file.size || 0) }}</small>
        <small v-else-if="!file">{{ x.sessionFiles.length }} 个文件 · {{ x.sessionArtifacts.length }} 份工件<template v-if="x.sessionReceipts.length"> · {{ x.sessionReceipts.length }} 份回执</template></small>
      </div>
      <button v-if="canCompileToWiki" type="button" class="text-btn wiki-btn" title="沉淀至知识图谱 Wiki（编译为草稿并经确认入库）" @click="compileToWiki">
        <el-icon><Collection /></el-icon><span>沉淀至 Wiki</span>
      </button>
      <button v-if="file" type="button" class="btn" :title="downloadTitle" :aria-label="downloadTitle" @click="x.downloadFile(file)">
        <el-icon><Download /></el-icon>
      </button>
      <button v-if="!overlay" type="button" class="btn expand" :title="x.expanded ? '退出全屏' : '全屏预览'" :aria-label="x.expanded ? '退出全屏' : '全屏预览'" @click="x.expanded = !x.expanded">
        <el-icon><component :is="x.expanded ? CopyDocument : FullScreen" /></el-icon>
      </button>
      <button ref="close" type="button" class="btn" title="关闭预览 (Esc)" aria-label="关闭预览" @click="x.closePreview()"><el-icon><Close /></el-icon></button>
    </header>

    <!-- 多工件快速切换条：一键切换本会话 HTML 简报 / 图表 / 报表 / Word / Excel / PPT / PDF / 业务回执 -->
    <div v-if="x.studioItems.length > 1" class="studio-switcher" role="tablist" aria-label="快速切换工件与文件">
      <button
        v-for="item in x.studioItems"
        :key="item.key"
        type="button"
        role="tab"
        class="sw-chip"
        :class="[{ active: file?.key === item.key }, item.kind || item.source]"
        :aria-selected="file?.key === item.key"
        :title="item.filename"
        @click="x.openPreview(item)"
      >
        <em class="sw-tag">{{ item.tag }}</em>
        <span class="sw-name">{{ item.filename }}</span>
      </button>
    </div>

    <div v-if="!file" class="directory">
      <input v-if="x.sessionFiles.length > 4" v-model="search" class="search" placeholder="查找文件" aria-label="查找文件" />
      <template v-if="x.sessionArtifacts.length">
        <h4>交互简报、图表与报表 · {{ x.sessionArtifacts.length }}</h4>
        <div v-for="art in x.sessionArtifacts" :key="art.id" class="artifact-row">
          <button type="button" class="artifact-link" @click="x.previewArtifact(art)">
            <el-icon><component :is="art.type === 'html' ? Monitor : art.type === 'chart' ? TrendCharts : Grid" /></el-icon>
            <div class="al-meta">
              <b>{{ art.title || (art.type === 'html' ? 'HTML 交互简报' : '数据工件') }}</b>
              <small v-if="art.subtitle">{{ art.subtitle }}</small>
            </div>
            <span class="al-badge" :class="art.type">{{ art.type === 'html' ? 'HTML 简报' : art.type === 'chart' ? '图表' : '报表' }}</span>
            <el-icon><ArrowRight /></el-icon>
          </button>
          <button type="button" class="al-locate" title="定位到对话位置" aria-label="定位到对话位置" @click="goTo(art)">定位</button>
        </div>
      </template>
      <template v-for="section in sections" :key="section.name">
        <h4 v-if="section.files.length">{{ section.name }} · {{ section.files.length }}</h4>
        <FileCards :files="section.files" small />
      </template>
      <template v-if="x.sessionReceipts.length">
        <h4>业务回执单 · {{ x.sessionReceipts.length }}</h4>
        <button v-for="r in x.sessionReceipts" :key="r.key" type="button" class="artifact-link" @click="x.openPreview(r)">
          <el-icon><DocumentChecked /></el-icon>
          <b>{{ r.filename }}</b><el-icon><ArrowRight /></el-icon>
        </button>
      </template>
      <p v-if="search && sections.every(s => !s.files.length)" class="hint">没有匹配的文件</p>
      <button v-if="missing.length" type="button" class="more" :disabled="fetching" @click="older">{{ fetching ? '正在读取…' : '加载更早的回复和文件' }}</button>
      <p v-if="!x.sessionFiles.length && !x.sessionArtifacts.length && !x.sessionReceipts.length" class="hint">上传的附件、生成的文件、交互简报和图表会显示在这里。</p>
    </div>

    <!-- 独立工件预览：HTML 交互简报 / 图表 / KPI 报表 -->
    <template v-else-if="isArtifact">
      <div class="toolbar">
        <span>{{ file.artifact?.type === 'html' ? 'HTML 交互简报（强隔离沙箱）' : file.artifact?.type === 'chart' ? '交互式图表' : 'KPI 数据报表' }}</span>
        <span class="space" />
        <template v-if="file.artifact?.type === 'html'">
          <button type="button" class="text-btn" @click="printHtmlArtifact">
            <el-icon><Printer /></el-icon>打印 / 导出 PDF
          </button>
          <button type="button" class="text-btn" @click="x.downloadFile(file)">
            <el-icon><Download /></el-icon>下载 .html
          </button>
        </template>
        <button v-if="!overlay" type="button" class="text-btn" @click="x.expanded = !x.expanded">
          <el-icon><FullScreen /></el-icon>{{ x.expanded ? '退出全屏' : '全屏放大' }}
        </button>
      </div>
      <div v-if="file.artifact?.type === 'html'" class="viewport html-stage">
        <iframe
          class="pane-html-frame"
          sandbox="allow-scripts"
          referrerpolicy="no-referrer"
          :srcdoc="file.artifact.html || ''"
          :title="file.artifact.title || 'HTML 交互简报'"
        />
      </div>
      <div v-else class="viewport">
        <ArtifactDeck :artifacts="[file.artifact]" preview />
      </div>
      <footer>
        <span class="space" />
        <button type="button" class="text-btn" @click="compileToWiki">
          <el-icon><Collection /></el-icon>沉淀至知识图谱 Wiki
        </button>
        <button type="button" class="ask" :disabled="x.busy" @click="askAboutArtifact">
          围绕此工件追问 <el-icon><TopRight /></el-icon>
        </button>
      </footer>
    </template>

    <!-- 业务回执单预览 -->
    <template v-else-if="isReceipt">
      <div class="toolbar">
        <span>业务回执单</span>
        <span class="space" />
        <button type="button" class="text-btn" @click="x.downloadFile(file)">导出 JSON</button>
      </div>
      <div class="viewport">
        <div class="receipt-paper">
          <BusinessResultCard :result="file.receipt" @navigate="x.navigate" />
        </div>
      </div>
    </template>

    <OfficePages v-else-if="result?.layout" :key="file.key" :page="result" :filename="file.filename"
      :loading="busy" :thumbs="thumbs" @turn="p => load(p, 0, result)" @ask="askAbout" />
    <template v-else>
      <div v-if="result" class="toolbar">
        <template v-if="result.kind === 'table'">
          <select v-if="result.sheets.length > 1" aria-label="切换工作表" :value="sheet" @change="load(1, Number($event.target.value), result)">
            <option v-for="(s, i) of result.sheets" :key="i" :value="i">{{ s }}</option>
          </select>
          <input v-model="filter" class="search" type="search" aria-label="筛选当前页" placeholder="筛选本页…" />
          <span v-if="filter">{{ visibleRows.length }} 行</span>
          <button type="button" class="btn" title="复制当前表格" aria-label="复制当前表格" @click="copyRows"><el-icon><CopyDocument /></el-icon></button>
        </template>
        <template v-else-if="result.image">
          <span>{{ result.kind === 'pdf' ? 'PDF' : result.width + ' × ' + result.height }}</span>
          <span class="space" />
          <button type="button" class="btn" :disabled="zoom <= 50" aria-label="缩小" @click="zoom -= 25"><el-icon><Minus /></el-icon></button>
          <button type="button" class="text-btn" title="适合窗口" @click="zoom = 100">{{ zoom }}%</button>
          <button type="button" class="btn" :disabled="zoom >= 250" aria-label="放大" @click="zoom += 25"><el-icon><Plus /></el-icon></button>
        </template>
        <template v-else>
          <span>{{ kindLabel }}</span><span class="space" />
          <button v-if="result.kind === 'markdown'" type="button" class="text-btn" @click="raw = !raw">{{ raw ? '查看排版' : '查看源码' }}</button>
          <button v-if="result.text" type="button" class="text-btn" @click="x.copy(result.text)">复制本页</button>
          <button v-if="isReply && file.task.artifacts?.length" type="button" class="text-btn" @click="x.downloadReport(file.task, 'xlsx')">导出 Excel</button>
        </template>
      </div>
      <div v-if="busy" class="status" role="status"><el-icon class="is-loading"><Loading /></el-icon> {{ isOffice ? '正在排版文档，首次打开可能需要几秒…' : '正在打开文件…' }}</div>
      <div v-else-if="error" class="status" role="alert">
        <el-icon :size="34"><Document /></el-icon><span>{{ error }}</span>
        <div><button type="button" class="text-btn" @click="load(1,0)">重新打开</button>
          <button type="button" class="text-btn" @click="x.downloadFile(file)">下载原件</button></div>
      </div>
      <div v-else-if="result" class="viewport" :class="result.kind" tabindex="0">
        <img v-if="result.image" :src="'data:image/jpeg;base64,' + result.image" :alt="file.filename" :style="{ width: zoom + '%' }" />
        <template v-else-if="result.kind === 'table'">
          <table v-if="columns" class="sheet">
            <thead><tr><th scope="col">#</th><th v-for="n in columns" :key="n" scope="col">{{ columnName(n) }}</th></tr></thead>
            <tbody>
              <tr v-for="row in visibleRows" :key="row.number" :class="{ selected: currentRow === row.number, first: row.number === 1 }">
                <th scope="row"><button type="button" :title="'引用第 ' + row.number + ' 行'" :aria-pressed="currentRow === row.number" @click="currentRow = currentRow === row.number ? 0 : row.number">{{ row.number }}</button></th>
                <td v-for="n in columns" :key="n" :class="{ numeric: isNumber(row.values[n-1]) }">{{ row.values[n-1] }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="!visibleRows.length || !columns" class="hint">{{ filter ? '本页没有匹配的记录' : '当前工作表为空' }}</p>
        </template>
        <pre v-else-if="raw || result.kind === 'text'" class="plain">{{ result.text }}</pre>
        <article v-else class="paper">
          <ReplyContent v-if="result.text" :text="result.text" />
          <WebSources v-if="isReply" :sources="file.task.web_sources" />
          <ArtifactDeck v-if="isReply && file.task.artifacts?.length" :artifacts="file.task.artifacts" compact preview />
          <template v-for="(b,i) in blocks" :key="i">
            <h3 v-if="b.kind === 'heading'">{{ b.text }}</h3>
            <div v-else-if="b.kind === 'rows'" class="table-scroll">
              <table><tbody><tr v-for="(row, ri) in b.rows" :key="ri"><td v-for="(cell, ci) in row" :key="ci">{{ cell }}</td></tr></tbody></table>
            </div>
            <p v-else>{{ b.text }}</p>
          </template>
          <p v-if="!blocks.length && !result.text" class="hint">本页没有可显示的文字或表格</p>
        </article>
      </div>
      <div v-if="result" class="caption">
        <span v-if="result.kind === 'table'">{{ result.rows.length ? '第 ' + (result.start + 1) + '–' + (result.start + result.rows.length) + ' 行' : '0 行' }}{{ result.total != null ? ' / 共 ' + result.total + ' 行' : '' }} · 点击行号可引用</span>
        <span v-if="result.note">{{ result.note }}</span>
        <button v-if="result.layout === false" type="button" class="text-btn" @click="load(1)">重新排版</button>
        <strong v-if="result.clipped">部分内容超出预览范围，请下载原件核对。</strong>
      </div>
      <footer v-if="result">
        <div v-if="result.more || page > 1" class="pages">
          <button type="button" class="btn" aria-label="上一页" :disabled="page === 1" @click="load(page - 1, sheet, result)"><el-icon><ArrowLeft /></el-icon></button>
          <span>{{ page }}{{ result.pages ? ' / ' + result.pages : '' }}</span>
          <button type="button" class="btn" aria-label="下一页" :disabled="!result.more" @click="load(page + 1, sheet, result)"><el-icon><ArrowRight /></el-icon></button>
        </div>
        <span class="space" />
        <button v-if="!isReply && result.kind !== 'image'" type="button" class="text-btn" :disabled="x.busy" @click="askAbout(false)">提取要点</button>
        <button type="button" class="ask" :disabled="x.busy" @click="askAbout(true)">{{ currentRow ? '引用第 ' + currentRow + ' 行' : '问小聚' }} <el-icon><TopRight /></el-icon></button>
      </footer>
    </template>
  </aside>
</template>

<script setup>
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { ArrowLeft, ArrowRight, Collection, Download, Close, CopyDocument, DocumentChecked, FullScreen, Loading, Document, Monitor, Plus, Minus, Printer, TopRight, TrendCharts, Grid } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import OfficePages from './OfficePages.vue'
import api from '@/api/client'
import FileCards from './FileCards.vue'
import WebSources from './WebSources.vue'
import ReplyContent from './ReplyContent.vue'
import ArtifactDeck from './ArtifactDeck.vue'
import BusinessResultCard from '@/components/BusinessResultCard.vue'
import { fileSize, fileType } from '@/composables/useXiaojuFiles'
import { printHtmlDocument, reportMarkdown } from '@/utils/richText'

const props = defineProps({ overlay: Boolean })
const emit = defineEmits(['focus-input'])
const x = inject('xiaoju')
const panel = ref(), close = ref(), width = ref(47)
const file = computed(() => x.selectedFile)
const isArtifact = computed(() => file.value?.source === 'artifact')
const isReceipt = computed(() => file.value?.source === 'receipt')
const isOffice = computed(() => ['DOC', 'DOCX', 'PPT', 'PPTX'].includes(fileType(file.value?.filename)))
const thumbs = shallowRef([])
const isReply = computed(() => file.value?.source === 'reply')
const downloadTitle = computed(() => {
  if (isReply.value) return '下载 Word'
  if (isArtifact.value) return file.value?.artifact?.type === 'html' ? '下载 .html 源码' : '导出 CSV'
  if (isReceipt.value) return '导出回执 JSON'
  return '下载原件'
})
const canCompileToWiki = computed(() => {
  if (!file.value) return false
  if (isReply.value || isArtifact.value) return true
  return Boolean(result.value?.text || result.value?.blocks?.length)
})
const result = shallowRef(null), busy = ref(false), error = ref(''), page = ref(1), sheet = ref(0)
const zoom = ref(100), raw = ref(false), filter = ref(''), currentRow = ref(0), search = ref(''), fetching = ref(false)
const sections = computed(() => {
  const list = x.sessionFiles.filter(f => f.filename.toLowerCase().includes(search.value.trim().toLowerCase()))
  return [{ name: '生成与导出', files: list.filter(f => !f.key.startsWith('upload:')) },
    { name: '我的附件', files: list.filter(f => f.key.startsWith('upload:')) }]
})
const missing = computed(() => x.messages.filter(m => m.role === 'assistant' && m.task_id && !x.taskFor(m)).reverse())
async function older() {
  fetching.value = true
  try {
    for (const m of missing.value.slice(0, 5)) await x.loadTask(m.task_id)
  } finally { fetching.value = false }
}
function goTo(art) {
  x.closePreview()
  nextTick(() => x.scrollArea?.querySelector('#artifact-' + CSS.escape(art.id))?.scrollIntoView({ block: 'center' }))
}
function resizeStart(e) { e.currentTarget.setPointerCapture(e.pointerId) }
function resize(e) {
  if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
  const rect = panel.value.parentElement.getBoundingClientRect()
  width.value = Math.max(34, Math.min(65, Math.round((rect.right - e.clientX) / rect.width * 100)))
}

watch(filter, () => { currentRow.value = 0 })
let controller
async function load(p = 1, s = 0, previous = null) {
  controller?.abort()
  const f = file.value
  const turning = previous?.layout === true && !!result.value?.layout && previous === result.value
  if (!turning) {
    result.value = null
    thumbs.value = []
  }
  error.value = filter.value = ''
  page.value = p
  sheet.value = s
  currentRow.value = 0
  busy.value = false
  if (!f || f.source === 'artifact' || f.source === 'receipt') return
  if (isReply.value) {
    result.value = { kind: 'reply', text: f.text }
    return
  }
  const request = new AbortController()
  controller = request
  busy.value = true
  try {
    const data = await api.post('/assistant/files/preview', {
      source: f.source, id: f.id, path: f.path || '', file_id: f.file_id, page: p, sheet: s,
      layout: previous?.layout,
      thumbnails: isOffice.value && !thumbs.value.some(t => t.page === p),
    }, { signal: request.signal, silent: true, timeout: 75000 })
    if (request.signal.aborted) return
    if (previous?.file_revision && previous.file_revision !== data.file_revision) {
      thumbs.value = []
      result.value = null
      error.value = '文件已更新，请重新打开并核对内容后再引用。'
      return
    }
    if (turning && !data.layout) throw new Error('暂时无法加载该页，请重试。')
    if (data.thumbnails) thumbs.value = data.thumbnails
    result.value = data
  } catch (err) {
    if (request.signal.aborted) return
    if ([40101, 40102, 40301, 40401].includes(err.code)) {
      result.value = null
      thumbs.value = []
    }
    if (turning && result.value) {
      page.value = result.value.page
      ElMessage.warning(err.message || '暂时无法加载该页，请重试。')
    } else error.value = err.message || '暂时无法预览，可以重试或下载原件。'
  } finally {
    if (!request.signal.aborted) busy.value = false
  }
}
watch(file, async f => {
  zoom.value = 100
  raw.value = false
  const pos = f && f.key === x.reference?.file.key ? x.reference.request : null
  await load(pos?.page, pos?.sheet, pos)
  if (file.value === f && pos?.row && result.value?.kind === 'table') {
    currentRow.value = pos.row
    await nextTick()
    panel.value?.querySelector('.sheet .selected')?.scrollIntoView({ block: 'center' })
  }
}, { immediate: true })
const kindLabel = computed(() => ({ slides: '幻灯片文字', document: '文档内容', reply: '汇报视图', markdown: 'Markdown', text: '纯文本' }[result.value?.kind]))
const visibleRows = computed(() => {
  const kw = filter.value.trim().toLowerCase()
  const data = result.value
  return (data?.rows || []).map((values, i) => ({ number: i + data.start + 1, values }))
    .filter(row => !kw || row.values.some(v => v.toLowerCase().includes(kw)))
})
const columns = computed(() => Math.max(0, ...result.value.rows.map(row => row.length)))
const isNumber = value => /^-?[0-9,.]+%?$/.test(value || '')
function columnName(n) {
  return (n > 26 ? columnName(Math.floor((n - 1) / 26)) : '') + String.fromCharCode(65 + ((n - 1) % 26))
}
function copyRows() {
  x.copy(visibleRows.value.map(row => row.values.join('\t')).join('\n'))
}
const blocks = computed(() => {
  const out = []
  for (const b of result.value?.blocks || []) {
    if (b.kind !== 'row') out.push(b)
    else {
      if (out.at(-1)?.kind !== 'rows') out.push({ kind: 'rows', rows: [] })
      out.at(-1).rows.push(b.cells)
    }
  }
  return out
})
function printHtmlArtifact() {
  if (!isArtifact.value || file.value?.artifact?.type !== 'html') return
  printHtmlDocument(file.value.artifact.title || 'HTML 交互简报', file.value.artifact.html || '')
}
function askAboutArtifact() {
  if (!file.value) return
  x.referenceFile(file.value, '', '请基于这份工件进一步分析或优化：', {})
  if (props.overlay || window.innerWidth < 1050) x.closePreview()
  nextTick(() => emit('focus-input'))
}
function compileToWiki() {
  const f = file.value
  if (!f || !x?.openWikiCompile) return
  if (isReply.value) {
    const md = reportMarkdown(f.text || '', f.task?.artifacts || [])
    x.openWikiCompile({
      title: f.task?.session_title || '小聚工作沉淀',
      content: md,
      sourceType: 'reply',
      taskId: f.task?.id || null,
      sessionId: x.sessionId || null,
    })
    return
  }
  if (isArtifact.value && f.artifact) {
    const art = f.artifact
    const content = art.type === 'html'
      ? (art.summary || art.subtitle || String(art.html || '').replace(/<style[\s\S]*?<\/style>/gi, '').replace(/<script[\s\S]*?<\/script>/gi, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 8000))
      : reportMarkdown(art.subtitle || '', [art])
    x.openWikiCompile({
      title: art.title || '小聚交互工件沉淀',
      content,
      sourceType: art.type,
      taskId: f.task_id || null,
      sessionId: x.sessionId || null,
      artifactId: art.id || null,
    })
    return
  }
  const textContent = result.value?.text || (result.value?.blocks || []).map(b => b.text || (b.cells || []).join(' | ')).join('\n')
  x.openWikiCompile({
    title: String(f.filename || '文档沉淀').replace(/\.[^.]+$/, ''),
    content: textContent,
    sourceType: 'file',
    sessionId: x.sessionId || null,
  })
}
function askAbout(manual) {
  const data = result.value
  let location = ''
  if (data.kind === 'table') {
    location = '的工作表「' + data.sheets[sheet.value] + '」'
    if (currentRow.value) location += '第 ' + currentRow.value + ' 行'
    else if (page.value > 1) location += '第 ' + (data.start + 1) + ' 行起'
  } else if (data.layout || ['pdf', 'slides'].includes(data.kind)) location = '第 ' + page.value + ' 页'
  else if (page.value > 1 || data.more) location = '第 ' + page.value + ' 段'
  x.referenceFile(file.value, location, manual ? '' : '请提取关键结论、数字和待办，标注每项依据的出处。', {
    page: page.value, sheet: sheet.value, row: currentRow.value || undefined, layout: data.layout, file_revision: data.file_revision,
  })
  if (props.overlay || window.innerWidth < 1050) x.closePreview()
  nextTick(() => emit('focus-input'))
}
function escape(e) {
  if (e.key === 'Escape' && !document.querySelector('.el-overlay-dialog:not([style*="display: none"])')) x.closePreview()
}
onMounted(() => {
  close.value?.focus({ preventScroll: true })
  window.addEventListener('keydown', escape)
})
onBeforeUnmount(() => { controller?.abort(); window.removeEventListener('keydown', escape) })
</script>

<style scoped>
.preview { --stroke: #e3e6ec; --accent: var(--jc-brand, #1b3275); position: relative; display: flex; flex: 0 0 clamp(365px, var(--pane-size), calc(100% - 385px)); flex-direction: column; min-width: 0; max-width: 100%; overflow: visible; background: #f5f6f8; color: #202838; font-size: 13px; border-left: 1px solid var(--stroke); }
.handle { position: absolute; inset: 0 auto 0 -4px; z-index: 3; width: 8px; cursor: col-resize; touch-action: none; }
.handle:hover, .handle:focus-visible { background: #1b327526; }
.preview.wide, .preview.overlay { position: absolute; inset: 0; z-index: 8; border: 0; }
.preview.wide .handle { display: none; }
header,footer,.toolbar,.pages { display: flex; align-items: center; gap: 6px; }
header,footer,.toolbar { padding: 9px 13px; background: white; border-bottom: 1px solid var(--stroke); }
header { min-height: 59px; }
footer { border-top: 1px solid var(--stroke); padding-block: 10px max(10px,env(safe-area-inset-bottom)); }
.toolbar,.pages { font-size: 12px; color: #536079; }
.toolbar { min-height: 45px; padding-block: 6px; flex-wrap: wrap; }
.title { flex: 1; display: grid; min-width: 0; gap: 2px; }
.title strong { font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.title small { color: #6b7689; font-size: 11px; }
button,input,select { color: inherit; font: inherit; }
button { background: none; border: 0; cursor: pointer; }
button:disabled { opacity: .42; cursor: default; }
.btn,.text-btn,.ask,.more { display: inline-flex; align-items: center; justify-content: center; flex: none; gap: 6px; border-radius: 8px; height: 31px; padding: 0 8px; }
.btn { width: 31px; font-size: 17px; color: #5a667c; }
.text-btn,.more { color: var(--accent); font-size: 12px; }
.btn:hover,.text-btn:hover,.more:hover { background: #eef2fa; color: var(--accent); }
.ask { background: var(--accent); color: #fff; padding-inline: 12px; }
.space { flex: 1; }
.directory { flex: 1; min-height: 0; padding: 17px; overflow-y: auto; }
.directory h4 { font-size: 12px; color: #697487; font-weight: 500; margin: 14px 0 8px; }
.directory h4:first-child { margin-top: 0; }
.artifact-link { display: flex; align-items: center; gap: 10px; width: 100%; padding: 14px; margin-bottom: 6px; border-radius: 11px; border: 1px solid var(--stroke); text-align: left; background: white; }
.artifact-link b { flex: 1; }
.artifact-link:hover { border-color: var(--accent); }
.search,select { width: 100%; min-width: 0; border-radius: 7px; padding: 6px 9px; border: 1px solid var(--stroke); background: white; }
.toolbar .search { flex: 1; min-width: 70px; }
select { width: auto; max-width: 47%; color: var(--accent); }
.status,.hint { color: #677286; text-align: center; line-height: 1.7; padding: 18px; }
.status { display: flex; flex-direction: column; gap: 10px; flex: 1; align-items: center; justify-content: center; }
.viewport { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; scrollbar-width: thin; }
.viewport:not(.table,.text) { padding: 18px; }
.viewport.image,.viewport.pdf { text-align: center; }
.viewport img,.paper { display: block; margin: auto; background: white; box-shadow: 0 2px 9px #20283e13; border: 1px solid var(--stroke); }
.viewport img { max-width: none; }
.paper { max-width: 850px; padding: clamp(18px, 3vw, 50px); min-height: 100%; font-size: 14px; line-height: 1.8; overflow-wrap: anywhere; }
.paper h3 { font-size: 18px; line-height: 1.45; margin: 18px 0 12px; color: var(--accent); }
.paper h3:first-child { font-size: 23px; margin-top: 0; }
.paper p { white-space: pre-wrap; margin: 0 0 10px; }
.slides .paper { min-height: auto; aspect-ratio: 16/10; border-top: 4px solid var(--accent); }
.plain { padding: 20px; margin: 0; font: 13px/1.7 ui-monospace,monospace; tab-size: 4; color: #303d56; white-space: pre-wrap; overflow-wrap: anywhere; }
.table-scroll { overflow: auto; margin-block: 16px; }
table { border-spacing: 0; border-collapse: separate; min-width: 100%; font-size: 12.5px; line-height: 1.55; background: white; font-variant-numeric: tabular-nums; }
th,td { padding: 8px 12px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--stroke); border-right: 1px solid var(--stroke); }
td { min-width: 94px; max-width: 330px; white-space: pre-wrap; overflow-wrap: anywhere; }
td.numeric { text-align: right; white-space: nowrap; }
th { background: #eff2f7; z-index: 1; font-size: 11px; font-weight: 500; text-align: center; color: #6a7588; }
thead th { position: sticky; top: 0; }
th:first-child { position: sticky; left: 0; padding-inline: 5px; min-width: 37px; }
thead th:first-child { z-index: 2; }
tbody th { padding: 0; }
tbody th button { display: block; width: 100%; padding: 9px 6px; }
.first td,.table-scroll tr:first-child td { background: #f6f8fc; font-weight: 600; color: var(--accent); }
tr:hover td { background: #f1f5fd; }
.selected td,.selected th { background: #e0ebff; }
.caption { display: flex; flex-wrap: wrap; gap: 3px 9px; padding: 8px 14px; font-size: 11px; color: #616e81; }
.caption:empty { display: none; }
.artifact-row { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.artifact-row .artifact-link { margin-bottom: 0; flex: 1; min-width: 0; }
.al-meta { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.al-meta b { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.al-meta small { font-size: 11px; color: #697487; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.al-badge { flex-shrink: 0; padding: 1px 6px; border-radius: 999px; font-size: 10.5px; background: var(--jc-brand-50); color: var(--jc-brand); }
.al-badge.table { background: var(--jc-up-bg); color: var(--jc-up); }
.al-locate { flex-shrink: 0; padding: 6px 8px; border: 1px solid var(--stroke); border-radius: 8px; background: white; color: #5a667c; font-size: 11.5px; }
.al-locate:hover { border-color: var(--accent); color: var(--accent); }
.studio-switcher {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  background: #f8f9fc;
  border-bottom: 1px solid var(--stroke);
  overflow-x: auto;
  scrollbar-width: none;
}
.studio-switcher::-webkit-scrollbar { display: none; }
.sw-chip {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 190px;
  height: 28px;
  padding: 0 9px;
  border: 1px solid var(--stroke);
  border-radius: 999px;
  background: white;
  color: #42506a;
  font-size: 12px;
}
.sw-chip:hover { border-color: var(--accent); color: var(--accent); }
.sw-chip.active { background: var(--accent); border-color: var(--accent); color: #fff; }
.sw-tag {
  font-style: normal;
  font-size: 10px;
  font-weight: 600;
  padding: 0 5px;
  border-radius: 4px;
  background: #eef2fa;
  color: var(--accent);
}
.sw-chip.active .sw-tag { background: rgba(255, 255, 255, .2); color: #fff; }
.sw-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wiki-btn { border: 1px solid #d4def2; background: #f3f7ff; }
.html-stage { padding: 0 !important; background: #fff; display: flex; flex-direction: column; }
.pane-html-frame { width: 100%; height: 100%; min-height: 460px; flex: 1; border: 0; background: #fff; }
.receipt-paper { max-width: 820px; margin: 0 auto; }
@media(max-width:1049px) {
  .preview { position: absolute; inset: 0; z-index: 8; border: 0; }
  .handle { display: none; }
}
@media(max-width:640px) {
  header,footer,.toolbar { padding-inline: 8px; gap: 3px; }
  .viewport:not(.table,.text) { padding: 9px; }
  .paper { padding: 16px; }
  .pages { gap: 2px; }
  .ask { padding-inline: 8px; font-size: 12px; }
  .preview:not(.wide) .expand { display: none; }
}
</style>
