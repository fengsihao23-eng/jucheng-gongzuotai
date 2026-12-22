<template>
  <button type="button" class="local-entry" :disabled="disabled || !auth.profile?.id"
          data-audit-private aria-haspopup="dialog" title="选择本地文件夹或多个文件" @click.stop="start">
    <el-icon :size="15" aria-hidden="true"><FolderOpened /></el-icon>本地文件夹
  </button>
  <el-dialog v-model="open" append-to-body destroy-on-close class="local-picker" width="min(640px, 94vw)"
             top="5vh" :title="review ? '核对待上传文件' : '选择本地资料'" :close-on-click-modal="false"
             :before-close="close" data-audit-private>
    <section class="local-content" data-audit-private @keydown.enter.stop @click.stop>
      <p class="privacy"><el-icon :size="15" aria-hidden="true"><Lock /></el-icon>
        <span>{{ review ? '只上传以下文件，不含本地文件夹路径。' : '文件名、大小和相对位置只在本机列出，勾选确认后才上传。关闭即清空。' }}</span>
      </p>
      <input ref="directory" hidden type="file" multiple webkitdirectory aria-label="从文件夹选择" @change="receive" />
      <input ref="individual" hidden type="file" multiple :accept="accepted" aria-label="从本机多选文件" @change="receive" />
      <template v-if="!review">
        <div class="local-actions">
          <el-button v-if="canChooseDirectory" :icon="FolderOpened" @click="directory?.click()">选择文件夹</el-button>
          <el-button :icon="Files" @click="individual?.click()">选择文件</el-button>
          <button v-if="rows.length" type="button" class="clear" @click="clear">全部清空</button>
        </div>
        <p v-if="!canChooseDirectory" class="note">当前浏览器不支持文件夹选择，可以一次选择多个文件。</p>
        <p v-if="!rows.length" class="note">{{ tip }}。请勿选择含密码或密钥的文件。</p>
        <div v-else class="search">
          <el-input v-model="query" type="search" :prefix-icon="Search" clearable autocomplete="off"
                    placeholder="搜索文件名或子目录" aria-label="搜索文件名或子目录" />
          <span>{{ matches.length }} / {{ rows.length }} 份</span>
        </div>
      </template>
      <p v-if="ignored && !review" role="status" class="note">已跳过 {{ ignored }} 份隐藏、系统、疑似凭证、重复、空白、超限或格式不支持的文件。</p>
      <p v-if="rows.length && !matches.length" role="status" class="note">没有匹配的文件，请调整关键词。</p>
      <div v-if="matches.length" class="local-list" role="group" :aria-label="review ? '待上传文件' : '可选文件'">
        <label v-for="item in matches.slice(0, shown)" :key="item.id" :class="{ marked: chosen.has(item.id) }">
          <input type="checkbox" :checked="chosen.has(item.id)" :disabled="!chosen.has(item.id) && selected.length >= limit"
                 @change="toggle(item)" />
          <span class="local-name"><strong>{{ item.file.name }}</strong><small v-if="item.folder">{{ item.folder }}</small></span>
          <small>{{ size(item.file.size) }}</small>
        </label>
        <button v-if="matches.length > shown" class="more" type="button" @click="shown += 60">显示更多文件</button>
      </div>
      <div class="local-summary" aria-live="polite">
        <b>已选 {{ selected.length }} 份 · {{ size(total) }}</b>
        <span v-if="warning" class="warn">{{ warning }}</span>
        <span v-else-if="mode !== 'imports'">本次最多可选 {{ limit }} 份</span>
      </div>
      <div class="local-actions end">
        <el-button @click="back">{{ review ? '返回选择' : '取消' }}</el-button>
        <el-button type="primary" :disabled="!selected.length || disabled || !!warning" @click="proceed">
          {{ review ? (mode === 'imports' ? '确认上传到资料导入' : '确认添加到小聚') : '核对已选文件' }}
        </el-button>
      </div>
    </section>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, onDeactivated, ref, shallowRef, watch } from 'vue'
import { Files, FolderOpened, Lock, Search } from '@element-plus/icons-vue'
import { useRoute } from 'vue-router'
import { useAuth } from '@/store/auth'
import { sessionChanged, sessionKey, sessionRevision } from '@/api/client'

const props = defineProps({
  mode: { type: String, default: 'assistant' },
  limit: { type: Number, default: Infinity },
  availableBytes: { type: Number, default: Infinity },
  context: String,
  disabled: Boolean,
})
const emit = defineEmits(['picked'])
const auth = useAuth(), route = useRoute()
const directory = ref(), individual = ref(), open = ref(false), review = ref(false)
const canChooseDirectory = 'webkitdirectory' in document.createElement('input')
const rows = shallowRef([]), query = ref(''), chosen = ref(new Set()), ignored = ref(0), shown = ref(60)
const mb = 1024 ** 2
const accepted = computed(() => {
  if (props.mode === 'roster') return '.xlsx,.csv'
  const common = '.xlsx,.xls,.csv,.doc,.docx,.ppt,.pptx,.pdf,.txt,.md,.png,.jpg,.jpeg'
  return common + (props.mode === 'imports' ? ',.xlsm,.markdown,.bmp,.tif,.tiff,.webp' : ',.tsv')
})
const tip = computed(() => props.mode === 'roster' ? '支持 XLSX 和 CSV，单份不超过 10 MB'
  : '支持表格、Word、PPT、PDF、文本和图片，单份不超过 50 MB')
const selected = computed(() => Array.from(chosen.value, id => rows.value[id]).filter(Boolean))
const matches = computed(() => {
  if (review.value) return selected.value
  const term = query.value.trim().normalize('NFKC').toLowerCase()
  return term ? rows.value.filter(row => row.keywords.includes(term)) : rows.value
})
const total = computed(() => selected.value.reduce((sum, row) => sum + row.file.size, 0))
const warning = computed(() => {
  if (props.limit <= 0 || selected.value.length > props.limit) return '附件数量已达上限，请先移除部分附件'
  if (total.value > props.availableBytes) return '人员档案附件总计不得超过 50 MB'
  return ''
})
const size = n => n >= mb ? (n / mb).toFixed(1) + ' MB' : n >= 1024 ? Math.ceil(n / 1024) + ' KB' : n + ' B'
watch([query, review], () => { shown.value = 60 })

// 浏览器提供的路径只用于本地展示和筛选。拒绝隐藏条目、应用缓存、备份及常见凭证。
const system = /^(?:__macosx|node_modules|appdata|library|system volume information|windows|cache|caches|programdata|program files(?: \(x86\))?|lost\+found|desktop\.ini|thumbs\.db|out|dist|build|venv)$/i
const secret = /(?:password|passwd|credential|secret|token|private[-_ ]?key|api[-_ ]?key|access[-_ ]?key|oauth|keychain|id_(?:rsa|dsa|ecdsa|ed25519)|(?:^|[._ -])(?:env|ssh|auth|cookies?|pem|keystore|pfx|key)(?:[._ -]|$)|密码|口令|密钥|私钥|凭证|令牌|登录信息)/i
function safePart(value) {
  const name = value.normalize('NFKC').trim()
  return !!name && !/^[.~$]|[\\/:\x00-\x1f\u202a-\u202e\u2066-\u2069]/.test(name)
    && !system.test(name) && !secret.test(name)
}

let ownerSession
function start() {
  if (props.disabled || !auth.profile?.id || auth.profile.workbench_enabled === false || sessionChanged()) return
  clear()
  ownerSession = sessionRevision()
  open.value = true
}
function current() {
  return open.value && !props.disabled && auth.profile?.id && !sessionChanged() && ownerSession === sessionRevision()
}
function receive(event) {
  const input = event.target
  if (!current() || (input !== directory.value && input !== individual.value)) {
    input.value = ''
    return
  }
  const next = [...rows.value]
  const known = new Set(next.map(r => r.signature))
  const extensions = accepted.value.split(',')
  const max = (props.mode === 'roster' ? 10 : 50) * mb
  for (const file of input.files || []) {
    const path = file.webkitRelativePath || file.name
    const parts = path.split('/')
    if (parts.at(-1) !== file.name || !parts.every(safePart)
        || !extensions.some(ext => file.name.toLowerCase().endsWith(ext)) || !file.size || file.size > max) {
      ignored.value++
      continue
    }
    const signature = JSON.stringify([path, file.size, file.lastModified])
    if (known.has(signature)) { ignored.value++; continue }
    known.add(signature)
    next.push({ id: next.length, file, signature, folder: parts.slice(0, -1).join(' / '),
      keywords: path.normalize('NFKC').toLowerCase() })
  }
  input.value = ''
  rows.value = next
  query.value = ''
}
function toggle(item) {
  if (chosen.value.has(item.id)) chosen.value.delete(item.id)
  else if (chosen.value.size < props.limit) chosen.value.add(item.id)
  if (!chosen.value.size) review.value = false
}
function back() {
  if (review.value) review.value = false
  else close()
}
function proceed() {
  if (!current()) return close()
  if (warning.value || !selected.value.length) return
  if (!review.value) { review.value = true; return }
  // 创建仅含文件名的副本，防止浏览器把 webkitRelativePath 用作 multipart 文件名。
  const picked = selected.value.map(({ file }) => new File([file], file.name, { type: file.type, lastModified: file.lastModified }))
  close()
  emit('picked', picked)
}
function clear() {
  rows.value = []
  chosen.value.clear()
  ignored.value = 0
  shown.value = 60
  review.value = false
  query.value = ''
  if (directory.value) directory.value.value = ''
  if (individual.value) individual.value.value = ''
}
function close() {
  open.value = false
  clear()
  ownerSession = undefined
}
function sessionEvent(e) {
  if (e.key === sessionKey || e.key === null) close()
}
watch([() => auth.profile?.id, () => auth.profile?.permission_revision, () => auth.profile?.workbench_enabled,
  () => auth.sessionEpoch, () => props.context, () => props.mode, () => props.disabled, () => route.fullPath],
  close, { flush: 'sync' })
watch(open, visible => {
  if (visible) {
    window.addEventListener('storage', sessionEvent)
    window.addEventListener('pagehide', close)
  } else {
    window.removeEventListener('storage', sessionEvent)
    window.removeEventListener('pagehide', close)
  }
}, { flush: 'sync' })
onBeforeUnmount(close)
onDeactivated(close)
</script>

<style scoped>
.local-entry, .clear, .more { border: 0; background: transparent; cursor: pointer; font: inherit; color: var(--jc-brand); }
.local-entry { display: inline-flex; align-items: center; justify-content: center; gap: 5px; font-size: 12px; line-height: 1.5;
  min-height: 30px; padding: 0 8px; border-radius: 8px; white-space: nowrap; }
.local-entry:hover:not(:disabled), .more:hover, .clear:hover { background: var(--jc-brand-50, #eef2fb); }
.local-entry:disabled { cursor: default; opacity: .55; }
.local-content { display: flex; flex-direction: column; gap: 14px; min-width: 0; max-height: 68vh; max-height: 68dvh;
  color: var(--jc-ink); font-size: 13px; line-height: 1.55; overflow-y: auto; }
.local-content p { margin: 0; }
.privacy, .local-actions, .local-summary, .search { display: flex; align-items: center; gap: 8px; }
.privacy { align-items: flex-start; color: var(--jc-ink-2); }
.privacy .el-icon { margin-top: 3px; flex: none; }
.local-actions, .local-summary { flex-wrap: wrap; }
.local-actions.end { justify-content: flex-end; }
.local-actions :deep(.el-button) { margin: 0; }
.local-actions .clear { margin-left: auto; padding: 5px; }
.search > span, .local-summary > span, .note, .local-list small { color: var(--jc-ink-3); font-size: 12px; }
.search > span { flex: none; }
.local-summary { justify-content: space-between; }
.local-summary .warn { color: var(--el-color-warning-dark-2); }
.local-list { min-height: 86px; overflow-y: auto; max-height: 36vh; max-height: 36dvh; overscroll-behavior: contain;
  border: 1px solid var(--jc-line); border-radius: 10px; }
.local-list label { display: flex; align-items: center; gap: 10px; padding: 10px 12px; min-height: 46px; cursor: pointer; }
.local-list label + label { border-top: 1px solid var(--jc-line); }
.local-list label.marked { background: var(--jc-brand-50, #eef2fb); }
.local-list input { flex: none; width: 16px; height: 16px; accent-color: var(--jc-brand); }
.local-name { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.local-name strong, .local-name small { display: block; }
.local-name strong { font-weight: 550; }
.more { width: 100%; padding: 10px; }
@media(max-width: 480px) {
  .local-content { gap: 10px; max-height: 74vh; max-height: 74dvh; }
  .local-actions :deep(.el-button) { padding-inline: 10px; min-height: 36px; }
  .local-actions .clear { margin-left: 0; }
}
</style>
