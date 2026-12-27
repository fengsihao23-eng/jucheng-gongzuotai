<!-- U8 · 沉淀至知识图谱 Wiki：调用 POST /kb-wiki/compile 生成可编辑编译草稿，经确认单或知识库标准流落库（绝不越权静默写库） -->
<template>
  <el-dialog
    v-model="visible"
    title="沉淀至知识图谱 Wiki"
    width="min(780px, calc(100vw - 24px))"
    align-center
    append-to-body
    destroy-on-close
    class="wiki-compile-dlg"
  >
    <div v-if="compiling" class="compile-loading" role="status">
      <el-icon class="is-loading" :size="24"><Loading /></el-icon>
      <span>正在将本轮成果编译为结构化 Wiki 词条并提取双向链接…</span>
    </div>

    <div v-else class="compile-body">
      <el-alert
        v-if="fallbackNotice"
        type="info"
        :closable="false"
        show-icon
        class="mb-12"
        :title="fallbackNotice"
      />
      <el-alert
        v-else
        type="success"
        :closable="false"
        show-icon
        class="mb-12"
        title="已生成 Wiki 编译草稿。核对并修改后，将通过知识库确认单或知识库录入页正式入库，不会静默写入。"
      />

      <el-form label-position="top" class="compile-form">
        <div class="row-2">
          <el-form-item label="词条标题" required>
            <el-input v-model="draft.title" maxlength="120" placeholder="请输入知识词条标题" />
          </el-form-item>
          <el-form-item label="建议分类">
            <el-input v-model="draft.category" maxlength="40" placeholder="如：项目复盘 / 制度流程 / 客户方案" />
          </el-form-item>
        </div>

        <el-form-item label="核心摘要">
          <el-input v-model="draft.summary" maxlength="300" placeholder="一句话概括该词条核心结论与适用范围" />
        </el-form-item>

        <div class="meta-strips">
          <div class="strip">
            <span class="strip-lbl">标签</span>
            <div class="chips">
              <el-tag
                v-for="(tag, idx) in draft.tags"
                :key="tag + idx"
                size="small"
                closable
                @close="draft.tags.splice(idx, 1)"
              >#{{ tag }}</el-tag>
              <input
                v-model="newTag"
                class="inline-add"
                placeholder="+ 添加标签回车"
                maxlength="24"
                @keydown.enter.prevent="addTag"
              />
            </div>
          </div>

          <div v-if="draft.wikilinks.length" class="strip">
            <span class="strip-lbl">双向链接</span>
            <div class="chips">
              <span v-for="lnk in draft.wikilinks" :key="lnk" class="wikilink-pill">[[{{ lnk }}]]</span>
            </div>
          </div>
        </div>

        <div class="editor-hd">
          <label class="editor-lbl">Wiki 正文（Markdown）</label>
          <div class="editor-tabs">
            <button type="button" :class="{ on: !previewMode }" @click="previewMode = false">编辑草稿</button>
            <button type="button" :class="{ on: previewMode }" @click="previewMode = true">排版预览</button>
          </div>
        </div>

        <el-input
          v-if="!previewMode"
          v-model="draft.content"
          type="textarea"
          :rows="11"
          maxlength="24000"
          placeholder="在此核对与完善结构化 Wiki 内容…"
        />
        <div v-else class="preview-box">
          <ReplyContent :text="draft.content || '暂无内容'" />
        </div>
      </el-form>
    </div>

    <template #footer>
      <div class="compile-ft">
        <el-button size="small" :disabled="compiling || !draft.content.trim()" @click="copyDraft">复制 Markdown</el-button>
        <span class="sp" />
        <el-button @click="visible = false">取消</el-button>
        <el-button :disabled="compiling || !draft.title.trim()" @click="goKbCreate">去知识库新建</el-button>
        <el-button type="primary" :disabled="compiling || !draft.title.trim() || !draft.content.trim()" @click="submitViaConfirm">
          发起知识库入库确认单
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'
import api from '@/api/client'
import ReplyContent from '@/views/xiaoju/ReplyContent.vue'

const props = defineProps({
  target: { type: Object, default: null },
})
const emit = defineEmits(['close', 'confirm-submit'])

const router = useRouter()
const visible = computed({
  get: () => Boolean(props.target),
  set: (v) => { if (!v) emit('close') },
})

const compiling = ref(false)
const fallbackNotice = ref('')
const previewMode = ref(false)
const newTag = ref('')
const draft = reactive({
  title: '',
  category: '工作沉淀',
  summary: '',
  content: '',
  tags: [],
  wikilinks: [],
})

function extractWikiLinks(text) {
  const found = new Set()
  const re = /\[\[([^\[\]\n]{1,60})\]\]/g
  let m
  while ((m = re.exec(String(text || ''))) !== null) {
    found.add(m[1].trim())
  }
  return [...found]
}

function buildLocalDraft(target) {
  const rawTitle = String(target.title || '小聚工作沉淀').replace(/\s+/g, ' ').trim().slice(0, 60)
  const rawText = String(target.content || '').trim()
  const firstPara = rawText.split(/\n+/).find(line => line.trim() && !line.trim().startsWith('#')) || ''
  return {
    title: rawTitle,
    category: target.category || '工作沉淀',
    summary: firstPara.replace(/[*`>#]/g, '').trim().slice(0, 140),
    content: rawText.startsWith('#') ? rawText : `# ${rawTitle}\n\n${rawText}`,
    tags: target.tags?.length ? [...target.tags] : ['小聚沉淀'],
    wikilinks: extractWikiLinks(rawText),
  }
}

async function runCompile(target) {
  if (!target) return
  compiling.value = true
  fallbackNotice.value = ''
  previewMode.value = false
  try {
    const res = await api.post('/kb-wiki/compile', {
      title: target.title || '',
      raw_text: String(target.content || '').slice(0, 20000),
      source_task_id: target.taskId || '',
      source_session_id: target.sessionId || '',
      category: target.category || '',
    }, { silent: true, timeout: 45000 })

    const compiled = res?.draft || res || {}
    const content = compiled.content_md || compiled.content || compiled.markdown || compiled.body || ''
    if (!content && !compiled.title) throw new Error('编译返回内容为空')
    draft.title = compiled.title || target.title || '小聚沉淀词条'
    draft.category = compiled.category || target.category || '工作沉淀'
    draft.summary = compiled.summary || ''
    draft.content = content || String(target.content || '')
    draft.tags = Array.isArray(compiled.tags) ? [...compiled.tags] : []
    const links = Array.isArray(compiled.wikilinks || compiled.links)
      ? (compiled.wikilinks || compiled.links).map(x => typeof x === 'string' ? x : (x.title || x.target_title || x.target || '')).filter(Boolean)
      : extractWikiLinks(draft.content)
    draft.wikilinks = [...new Set(links)]
  } catch (err) {
    // 隐私拦截或权限拒绝必须明确告知用户，绝不跳过安全校验走本地兜底
    if ([40001, 40301].includes(err?.code)) {
      draft.title = target.title || ''
      draft.summary = ''
      draft.content = ''
      draft.tags = []
      draft.wikilinks = []
      fallbackNotice.value = err.message || '当前内容触发知识库隐私或权限拦截，请清理敏感信息后再试。'
      return
    }
    const local = buildLocalDraft(target)
    Object.assign(draft, local)
    fallbackNotice.value = err?.message
      ? `自动编译暂未完成（${err.message}），已先按原文整理为本地草稿，核对后可走确认单入库。`
      : '已按当前内容整理为结构化 Wiki 草稿，确认后将走标准确认单或知识库页面录入。'
  } finally {
    compiling.value = false
  }
}

watch(() => props.target, (t) => {
  if (t) runCompile(t)
}, { immediate: true })

function addTag() {
  const val = newTag.value.trim().replace(/^#/, '')
  if (val && !draft.tags.includes(val) && draft.tags.length < 10) draft.tags.push(val)
  newTag.value = ''
}

function buildMarkdownBundle() {
  const metaLines = [
    draft.category ? `> 分类：${draft.category}` : '',
    draft.tags.length ? `> 标签：${draft.tags.map(t => '#' + t).join(' ')}` : '',
    draft.summary ? `> 摘要：${draft.summary}` : '',
  ].filter(Boolean).join('\n')
  return [metaLines, draft.content].filter(Boolean).join('\n\n')
}

async function copyDraft() {
  try {
    await navigator.clipboard.writeText(buildMarkdownBundle())
    ElMessage.success('已复制 Wiki 草稿 Markdown')
  } catch {
    ElMessage.warning('复制失败，请手动选中正文复制')
  }
}

function submitViaConfirm() {
  const title = draft.title.trim()
  const body = draft.content.trim()
  if (!title || !body) return
  const tagsText = draft.tags.length ? `标签：${draft.tags.join('、')}` : ''
  const prompt = [
    `请帮我将以下已核对的 Wiki 草稿沉淀到知识库（请先生成知识库入库确认单，等我确认后再正式写入）：`,
    `标题：${title}`,
    draft.category ? `分类：${draft.category}` : '',
    draft.summary ? `摘要：${draft.summary}` : '',
    tagsText,
    '正文：',
    body.slice(0, 12000),
  ].filter(Boolean).join('\n')
  emit('confirm-submit', {
    title,
    category: draft.category,
    summary: draft.summary,
    tags: [...draft.tags],
    content: body,
    prompt,
  })
  visible.value = false
}

async function goKbCreate() {
  try {
    sessionStorage.setItem('jc_wiki_draft', JSON.stringify({
      title: draft.title.trim(),
      category: draft.category.trim(),
      summary: draft.summary.trim(),
      tags: [...draft.tags],
      content: draft.content,
    }))
    await navigator.clipboard.writeText(buildMarkdownBundle()).catch(() => {})
  } catch { /* ignore */ }
  visible.value = false
  ElMessage.success('草稿已复制并带往知识库，请新建词条并按流程提交')
  router.push('/kb')
}
</script>

<style scoped>
.mb-12 { margin-bottom: 12px; }
.compile-loading {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 52px 16px;
  color: var(--jc-ink-2);
  font-size: 13.5px;
}
.row-2 {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr);
  gap: 12px;
}
.meta-strips {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 14px;
  padding: 10px 12px;
  border-radius: 9px;
  background: var(--jc-surface-2);
  border: 1px solid var(--jc-line-2);
}
.strip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.strip-lbl {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--jc-ink-3);
  min-width: 52px;
}
.chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex: 1;
}
.inline-add {
  width: 118px;
  height: 24px;
  padding: 0 8px;
  border: 1px dashed var(--jc-line);
  border-radius: 5px;
  background: var(--jc-surface);
  color: var(--jc-ink);
  font-size: 12px;
  outline: none;
}
.inline-add:focus { border-color: var(--jc-brand); }
.wikilink-pill {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  font-size: 11.5px;
  font-weight: 500;
}
.editor-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
}
.editor-lbl {
  font-size: 13px;
  font-weight: 500;
  color: var(--jc-ink);
}
.editor-tabs {
  display: inline-flex;
  padding: 2px;
  border-radius: 7px;
  border: 1px solid var(--jc-line);
  background: var(--jc-surface-2);
}
.editor-tabs button {
  padding: 3px 10px;
  border: 0;
  border-radius: 5px;
  background: transparent;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.editor-tabs button.on {
  background: var(--jc-surface);
  color: var(--jc-brand);
  font-weight: 500;
  box-shadow: 0 1px 2px rgba(20, 24, 40, .08);
}
.preview-box {
  max-height: 310px;
  overflow-y: auto;
  padding: 14px 16px;
  border: 1px solid var(--jc-line);
  border-radius: 8px;
  background: var(--jc-surface);
}
.preview-box :deep(.md) { font-size: 13.5px; line-height: 1.7; }
.compile-ft {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.compile-ft .sp { flex: 1; }
@media (max-width: 600px) {
  .row-2 { grid-template-columns: minmax(0, 1fr); }
}
</style>
