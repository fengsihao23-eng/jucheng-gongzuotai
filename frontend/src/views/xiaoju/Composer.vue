<!-- 小聚旗舰输入框：自动增高、拖拽/粘贴文件、中文语音输入、7 款旗舰模型与思考深度、发送/停止。Enter 发送，Shift+Enter 换行。 -->
<template>
  <form class="composer" :class="{ drag, large: hero, recording: voice.listening.value }" @submit.prevent="send" @dragover.prevent="drag = true" @dragleave.self="drag = false" @drop.prevent="onDrop">
    <!-- U15 · `/` 斜杠快捷指令菜单 -->
    <div v-if="slashOpen" class="slash-menu" role="listbox" aria-label="快捷指令菜单">
      <div class="slash-hd">
        <span class="slash-title">斜杠快捷指令</span>
        <div class="slash-cats">
          <button
            v-for="cat in slashCategories"
            :key="cat"
            type="button"
            class="slash-cat"
            :class="{ on: slashCat === cat }"
            @mousedown.prevent="slashCat = cat; slashIndex = 0"
          >{{ cat }}</button>
        </div>
        <button type="button" class="slash-mgr-btn" @mousedown.prevent="slashManagerOpen = true">
          管理我的指令
        </button>
      </div>
      <div class="slash-items">
        <button
          v-for="(item, idx) in filteredSlash"
          :key="item.id"
          type="button"
          role="option"
          class="slash-item"
          :class="{ active: idx === slashIndex }"
          :aria-selected="idx === slashIndex"
          @mouseenter="slashIndex = idx"
          @mousedown.prevent="applySlash(item)"
        >
          <code class="sl-cmd">{{ item.trigger }}</code>
          <span class="sl-main">
            <b>{{ item.title }}</b>
            <small>{{ item.prompt }}</small>
          </span>
          <span class="sl-cat">{{ item.category }}</span>
        </button>
        <p v-if="!filteredSlash.length" class="slash-empty">没有匹配的快捷指令，可点击右上角「管理我的指令」新建。</p>
      </div>
      <div class="slash-ft">
        <span>↑↓ 选择 · Enter 填充 · Esc 关闭</span>
      </div>
    </div>

    <!-- U12 · 录音动态声波 / 时长倒计时 / 静音检测 / 自动发送开关 -->
    <div v-if="voice.busy.value" class="voice-bar" role="status" aria-live="polite">
      <span v-if="voice.listening.value" class="voice-waves dynamic" aria-hidden="true">
        <i v-for="(lvl, idx) in voice.waveBars.value" :key="idx" :style="{ height: Math.max(4, Math.round(lvl * 18)) + 'px' }" />
      </span>
      <i v-else class="spin" aria-hidden="true" />
      <span class="voice-text">
        <template v-if="voice.status.value === 'starting'">正在启用麦克风…</template>
        <template v-else-if="voice.status.value === 'transcribing'">正在转文字…</template>
        <template v-else-if="voice.interimText.value">{{ voice.interimText.value }}</template>
        <template v-else>录音中 {{ formatDuration(voice.durationSec.value) }}</template>
      </span>
      <span v-if="voice.listening.value" class="voice-countdown jc-num" :class="{ urgent: voice.remainingSec.value <= 10 }">
        剩余 {{ voice.remainingSec.value }}s
      </span>
      <button type="button" class="voice-cancel" aria-label="取消语音输入" @click="voice.cancel">取消</button>
      <button v-if="voice.listening.value" type="button" class="voice-done" aria-label="完成语音" @click="stopVoice">完成</button>
    </div>
    <div v-if="voice.listening.value" class="voice-meta-row">
      <small v-if="voice.silenceHint.value" class="voice-silence">{{ voice.silenceHint.value }}</small>
      <small v-else class="voice-help">最长 {{ voice.limit.value }} 秒 · {{ voiceAutoSend ? '转写后将自动发送' : '转写后先填入输入框编辑' }}</small>
      <label class="voice-auto-toggle">
        <input v-model="voiceAutoSend" type="checkbox" />
        <span>转写后自动发送</span>
      </label>
    </div>
    <div v-if="voice.errorMessage.value" class="voice-notice" role="alert">
      <span>{{ voice.errorMessage.value }}</span>
      <button type="button" aria-label="关闭语音提示" @click="voice.cancel">×</button>
      <div>
        <button v-if="voice.canImport.value" type="button" @click="audioFile?.click()">选择录音转文字</button>
        <button type="button" @click="voice.cancel(); box?.focus()">改用键盘听写</button>
      </div>
    </div>
    <input v-if="voice.errorMessage.value && voice.canImport.value" ref="audioFile" type="file" multiple accept="audio/*" hidden aria-label="选择录音文件" @change="chooseAudio" />
    <input ref="imageInput" type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden aria-label="选择图片" @change="chooseImages" />

    <div v-if="x.reference" class="citation">
      <button type="button" @click="x.openPreview(x.reference.file)">引用 · {{ x.reference.file.filename }} {{ x.reference.location }}</button>
      <button type="button" aria-label="取消引用" @click="x.reference = null">×</button>
    </div>
    <div v-if="x.uploads.length" class="upload-progress" role="status">
      <div v-for="(item, i) in x.uploads" :key="i">
        <span>{{ item.file.name }}</span><small>{{ item.error || item.state }}</small>
        <button v-if="item.error" type="button" :disabled="!canAttach" @click="x.uploadFiles([item.file])">重试</button>
        <button v-if="item.error" type="button" aria-label="移除失败文件" @click="x.uploads.splice(i,1)">×</button>
      </div>
    </div>
    <!-- U11 · 图片缩略图附件网格 + 普通文件附件条 -->
    <div v-if="imageAttachments.length" class="img-strip" aria-label="已添加图片">
      <div v-for="img in imageAttachments" :key="img.id" class="img-tile">
        <button type="button" class="img-open" :title="'预览图片 ' + img.filename" @click="x.openPreview(uploadFile(img))">
          <img v-if="img.preview_url" :src="img.preview_url" :alt="img.filename" />
          <span v-else class="img-fallback">{{ img.filename }}</span>
        </button>
        <span class="img-name" :title="img.filename">{{ img.filename }}</span>
        <button type="button" class="img-del" title="移除图片" aria-label="移除图片" @click="$emit('remove', img.id)">×</button>
      </div>
    </div>
    <div v-if="otherAttachments.length" class="files">
      <span v-for="f in otherAttachments" :key="f.id" class="file">
        <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden="true"><path d="M4 2.5h5l3 3V13a.5.5 0 0 1-.5.5h-7A.5.5 0 0 1 4 13z M9 2.5v3h3" fill="none" stroke="currentColor" stroke-width="1.2" /></svg>
        <button type="button" class="fn" :title="'预览 ' + f.filename" :aria-label="'预览 ' + f.filename" @click="x.openPreview(uploadFile(f))">{{ f.filename }}</button>
        <small>已上传</small>
        <button type="button" aria-label="移除附件" @click="$emit('remove', f.id)">×</button>
      </span>
    </div>

    <div v-if="attachments.length && !model.trim()" class="file-prompts">
      <button v-for="item in filePrompts" :key="item.label" type="button" @click="model = item.text; x.webSearch = false; x.businessEnabled = !!item.business; box?.focus()">{{ item.label }}</button>
    </div>
    <textarea ref="box" v-model="model" rows="1" :placeholder="placeholder" :maxlength="executing ? 4000 : 16000" :disabled="disabled"
      aria-label="向小聚描述需求" @keydown="onKeydown" @input="grow" @paste="onPaste" />

    <p v-if="x.restricted && !executing" class="search-note">本会话仅可查阅授权资料，其他事项请新建对话。</p>
    <p v-else-if="x.webSearch && x.automaticMode && !executing" class="search-note" role="status">
      <template v-if="x.businessEnabled">分开写公开主题和内部问题，例如「联网主题：教育数字化政策」换行「结合我的运营项目写方案」。</template>
      不会自动附带企业记录或文件正文，请勿在检索词中填写敏感信息。
    </p>
    <p v-else-if="x.businessEnabled && !executing" class="search-note" role="status">{{ wantsImport ? '发送后，符合条件的台账记录将直接写入，存疑项请你补充。' : '本次按你的业务权限办理，写入前会请你确认。' }}</p>
    <p v-else-if="hasLedger && wantsImport && !executing" class="search-note" role="status">需要写入台账时，请先开启「公司业务」。</p>
    <div class="bar">
      <button type="button" class="tool" :disabled="disabled || !canAttach" title="添加文件（支持拖拽或 Ctrl+V 粘贴截图）" aria-label="添加文件" @click="$emit('attach')">
        <i v-if="uploading" class="spin" />
        <svg v-else viewBox="0 0 20 20" width="18" height="18"><path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" /></svg>
      </button>

      <!-- U11 · 发图快捷按钮（直接选图或 Ctrl+V 粘贴截图） -->
      <button
        v-if="!x.rosterOnly"
        type="button"
        class="tool"
        :disabled="disabled || !canAttach"
        title="发送图片 / 截图（也可直接 Ctrl+V 粘贴截图）"
        aria-label="发送图片"
        @click="imageInput?.click()"
      >
        <el-icon :size="17"><Picture /></el-icon>
      </button>

      <!-- 语音输入麦克风按钮 -->
      <button
        type="button"
        class="tool voice-btn"
        :class="{ active: voice.listening.value }"
        :disabled="disabled"
        :title="voice.busy.value ? voiceLabel : '语音输入（普通话转文字）'"
        :aria-label="voiceLabel"
        :aria-pressed="voice.listening.value"
        @click="toggleVoice"
      >
        <svg v-if="!voice.listening.value" viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round">
          <rect x="7.5" y="3" width="5" height="9" rx="2.5" />
          <path d="M4.8 9.8a5.2 5.2 0 0 0 10.4 0M10 15v2.5M7.5 17.5h5" />
        </svg>
        <svg v-else viewBox="0 0 20 20" width="16" height="16" fill="currentColor">
          <rect x="5.5" y="5.5" width="9" height="9" rx="2" />
        </svg>
      </button>

      <div v-if="!executing && (x.automaticMode || x.rosterOnly)" class="scope-pair" role="group" aria-label="本轮使用范围">
        <button v-if="x.automaticMode" type="button" class="tool search-btn" :disabled="disabled || x.restricted"
          :aria-pressed="x.webSearch" aria-label="联网搜索" :title="x.webSearch ? '关闭本次联网搜索' : '本次联网搜索公开资料'"
          @click="x.webSearch = !x.webSearch">
          <svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linecap="round" aria-hidden="true">
            <circle cx="10" cy="10" r="7.5" /><ellipse cx="10" cy="10" rx="3.35" ry="7.5" />
            <path d="M2.5 10h15" />
          </svg>
          <span>联网</span>
        </button>

        <button type="button" class="tool search-btn business-switch" :disabled="disabled || x.restricted"
          :aria-pressed="x.businessEnabled" aria-label="公司业务" :title="x.businessEnabled ? '关闭本次公司业务' : '按当前权限使用公司业务'"
          @click="x.businessEnabled = !x.businessEnabled">
          <svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round" aria-hidden="true">
            <rect x="2.3" y="6.2" width="15.4" height="10.2" rx="2" /><path d="M6.7 6.2v-2a1 1 0 0 1 1-1h4.6a1 1 0 0 1 1 1v2M2.5 10a18 18 0 0 0 15 0M10 10.5V13" />
          </svg>
          <span>公司业务</span>
        </button>
      </div>
      <!-- 7 款旗舰模型 + 思考深度下拉 -->
      <el-dropdown v-if="displayModels.length" trigger="click" :disabled="executing" @command="onOption">
        <button type="button" class="chip" :disabled="executing" :title="`${modelLabel} · ${THINK[thinking] || '标准'}`" aria-label="选择模型与思考深度">
          <span class="model-dot" aria-hidden="true" />
          <span class="model-name">{{ modelLabel }}</span>
          <span class="thinking">{{ THINK[thinking] || '标准' }}</span>
          <svg viewBox="0 0 16 16" width="10" height="10" aria-hidden="true"><path d="M5 6.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" /></svg>
        </button>
        <template #dropdown>
          <el-dropdown-menu class="xj-model-menu">
            <div class="menu-sec-hd">思考深度</div>
            <el-dropdown-item v-for="t in Object.keys(THINK)" :key="t" :command="{ thinking: t }" :class="{ on: t === thinking }">
              <div class="think-opt">
                <span>{{ THINK[t] }}</span>
                <small class="hint">{{ THINK_HINT[t] }}</small>
              </div>
            </el-dropdown-item>
            <template v-if="displayModels.length > 1">
              <div class="menu-sec-hd divided">可用模型（{{ displayModels.length }}）</div>
              <el-dropdown-item
                v-for="m in displayModels"
                :key="m.id"
                :command="{ model: m.id }"
                :class="{ on: m.id === activeModelId }"
              >
                <div class="model-opt">
                  <div class="model-opt-top">
                    <b>{{ m.name }}</b>
                    <span v-if="m.badge" class="m-badge">{{ m.badge }}</span>
                    <span v-if="m.vendor" class="m-vendor">{{ m.vendor }}</span>
                  </div>
                  <small v-if="m.desc" class="m-desc">{{ m.desc }}</small>
                </div>
              </el-dropdown-item>
            </template>
          </el-dropdown-menu>
        </template>
      </el-dropdown>

      <span class="sp" />

      <button v-if="executing" type="button" :disabled="x.cancelling" class="send stop" title="停止" aria-label="停止执行" @click="$emit('stop')">
        <span class="sq" />
      </button>
      <button v-if="!executing || model.trim()" type="submit" class="send" :disabled="disabled || voice.busy.value || !!x.uploads.length || !model.trim()" :title="executing ? '补充要求' : '发送'" aria-label="发送需求">
        <svg viewBox="0 0 20 20" width="16" height="16"><path d="M10 15.5v-11M5.5 9L10 4.5 14.5 9" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" /></svg>
      </button>
    </div>
    <div v-if="!executing && (x.automaticMode || x.rosterOnly)" class="file-origins">
      <LocalFolderPicker :mode="x.rosterOnly ? 'roster' : 'assistant'" :context="x.sessionId"
        :limit="Math.max(0, 20 - attachments.length - x.uploads.length)" :disabled="disabled || !canAttach || uploading || x.restoring"
        :available-bytes="x.rosterOnly ? 50 * 1024 ** 2 - attachments.reduce((n, f) => n + f.size, 0) : Infinity"
        @picked="files => emit('files', files)" />
      <WecomImport ref="wecomPicker" destination="assistant" :context="x.sessionId"
        :limit="Math.max(0, 20 - attachments.length - x.uploads.length)"
        :disabled="disabled || !canAttach || uploading || x.restoring || attachments.length + x.uploads.length >= 20"
        @connected="x.connectedWecom" @blocked="x.connectedWecom" @attached="x.attachWecom" />
    </div>
    <div v-if="drag" class="drop">松开即可添加文件或图片</div>
    <SlashCommandManager v-model="slashManagerOpen" />
  </form>
</template>

<script setup>
import { computed, inject, nextTick, onMounted, ref, watch } from 'vue'
import { Picture } from '@element-plus/icons-vue'
import { isImageFile, uploadFile } from '@/composables/useXiaojuFiles'
import LocalFolderPicker from '@/components/LocalFolderPicker.vue'
import WecomImport from '@/components/WecomImport.vue'
import SlashCommandManager from '@/components/xiaoju/SlashCommandManager.vue'
import { useAuth } from '@/store/auth'
import { canRoster, rosterPrompt } from '../hr/roster'
import { useVoiceInput } from '@/composables/useVoiceInput'
import { useXiaojuPersonas } from '@/composables/useXiaojuPersonas'

const THINK = { off: '快速', medium: '标准', high: '深入' }
const THINK_HINT = { off: '简单查询，回复最快', medium: '大多数业务与分析', high: '复杂推演、多步办理与画图' }

const model = defineModel({ type: String, default: '' })
const selectedModel = defineModel('selectedModel', { type: String, default: '' })
const thinking = defineModel('thinking', { type: String, default: 'medium' })
const props = defineProps({
  attachments: { type: Array, default: () => [] },
  models: { type: Array, default: () => [] },
  modelCatalog: { type: Array, default: () => [] },
  disabled: Boolean,
  executing: Boolean,
  uploading: Boolean,
  canAttach: Boolean,
  hero: Boolean,
})
const emit = defineEmits(['send', 'stop', 'attach', 'files', 'remove', 'options'])

const box = ref()
const wecomPicker = ref()
const drag = ref(false)
const audioFile = ref()
const imageInput = ref()
const slashManagerOpen = ref(false)
const slashDismissed = ref(false)
const slashCat = ref('全部')
const slashIndex = ref(0)
const voiceAutoSend = ref(localStorage.getItem('xj_voice_auto_send') === '1')
watch(voiceAutoSend, (v) => {
  try { localStorage.setItem('xj_voice_auto_send', v ? '1' : '0') } catch { /* ignore */ }
})

const x = inject('xiaoju')
const auth = useAuth()
const { templates: slashTemplates, fetchPersonas } = useXiaojuPersonas()
onMounted(() => { fetchPersonas() })

const imageAttachments = computed(() => props.attachments.filter(isImageFile))
const otherAttachments = computed(() => props.attachments.filter(f => !isImageFile(f)))

// U15 · `/` 斜杠快捷指令菜单逻辑
const slashQuery = computed(() => {
  const val = String(model.value || '')
  if (!val.startsWith('/') || val.includes('\n') || props.executing) return null
  return val.slice(1).trim().toLowerCase()
})
const slashCategories = computed(() => ['全部', ...new Set(slashTemplates.value.map(t => t.category || '其他'))])
const filteredSlash = computed(() => {
  if (slashQuery.value === null) return []
  const kw = slashQuery.value
  return slashTemplates.value.filter(t => {
    if (slashCat.value !== '全部' && (t.category || '其他') !== slashCat.value) return false
    if (!kw) return true
    return [t.trigger, t.title, t.category, t.prompt].some(s => String(s || '').toLowerCase().includes(kw))
  })
})
const slashOpen = computed(() => slashQuery.value !== null && !slashDismissed.value)
watch(model, (v) => {
  if (!String(v || '').startsWith('/')) {
    slashDismissed.value = false
    slashCat.value = '全部'
    slashIndex.value = 0
  } else {
    slashDismissed.value = false
    slashIndex.value = 0
  }
})
function applySlash(item) {
  if (!item) return
  model.value = item.prompt || ''
  if (item.business_enabled) x.businessEnabled = true
  if (item.web_search) x.webSearch = true
  if (item.persona_id && !x.selectedPersonaId) x.selectedPersonaId = item.persona_id
  slashDismissed.value = true
  nextTick(() => { grow(); box.value?.focus() })
}

const wantsImport = computed(() => props.attachments.length && !/不要|不必|不能|暂不|禁止|仅核对|先确认/.test(model.value) && /(?:智能|自动)(?:整理并)?(?:导入|入库|登记|写入|录入)/.test(model.value))
const hasLedger = computed(() => auth.hasMenu('imports') && (
  (auth.hasMenu('contracts') && (auth.can('contracts:write') || auth.can('contracts:archive'))) ||
  (auth.hasMenu('opportunities') && auth.can('opp:write')) ||
  (auth.hasMenu('projects') && (auth.can('milestone:write') || auth.can('project:key')))))
const filePrompts = computed(() => {
  if (x.rosterOnly) return [{ label: '录入员工档案', text: rosterPrompt, business: true }]
  if (imageAttachments.value.length && !otherAttachments.value.length) {
    return [
      { label: '核对金额与条款', text: '帮我核对这张图里的金额、税率、日期和关键条款，标出异常或需确认之处。' },
      { label: '识别表格转 Excel', text: '请完整识别图片中的表格数据，整理成清晰表格并生成可下载的 Excel 文件。' },
      { label: '提取文字与要点', text: '请提取图片中的核心文字、数据与待办事项，按条理归纳总结。' },
      { label: '结合业务台账核验', business: true, text: '请识别图片中的单据或报表信息，并结合工作台相关业务数据帮我交叉核对。' },
    ]
  }
  return [
    ...(auth.hasMenu('imports') && x.catalog.business_operations?.includes('imports.upload')
      ? [{ label: '核对业务台账', business: true, text: '请逐份核对附件的业务数据，整理台账导入清单，列出重复和异常项后等我确认。' }] : []),
    ...(hasLedger.value && props.attachments.every(f => /\.(xlsx|csv)$/i.test(f.filename) && !f.personnel)
      ? [{ label: '智能导入', business: true, text: '请智能导入附件到业务台账，需核对时让我补充。' }] : []),
    ...(canRoster(auth) && props.attachments.every(f => /\.(xlsx|csv)$/i.test(f.filename)) ? [{ label: '录入员工档案', text: rosterPrompt, business: true }] : []),
    { label: '提取要点', text: '请逐份阅读附件，归纳主要结论、关键数字与待确认事项，注明页码或工作表和行号。' },
    props.attachments.length > 1
      ? { label: '对比差异', text: '请按共同字段对齐这些附件，列出新增、缺失、重复及数值差异，保留原文件位置并生成 Excel 差异表。' }
      : { label: '检查异常', text: '请检查附件中的重复、缺失、金额与日期矛盾，按严重程度列出问题、依据和建议，不修改原件。' },
    { label: '整理成 Word', text: '请把附件整理成可下载的 Word 汇报稿，先写结论，再列证据与行动项，注明出处。' },
  ]
})
const voice = useVoiceInput({
  onFinalText: (chunk) => {
    const cur = model.value || ''
    const sep = cur && !/[\s，。！？、；：]$/.test(cur) ? ' ' : ''
    const value = `${cur}${sep}${chunk}`
    const max = props.executing ? 4000 : 16000
    model.value = value.slice(0, Math.max(max, cur.length))
    if (value.length > max) voice.errorMessage.value = '已达到输入长度上限，超出的语音文字未填入。'
    nextTick(() => {
      grow()
      if (voiceAutoSend.value && !props.disabled && !x.uploads.length && model.value.trim() && value.length <= max) {
        emit('send')
      } else {
        box.value?.focus()
      }
    })
  },
})

const displayModels = computed(() => {
  if (props.modelCatalog?.length) return props.modelCatalog
  return (props.models || []).map((id) => ({
    id,
    name: id.replace(/^deepseek-/, 'DeepSeek ').replace(/^claude-/, 'Claude '),
    vendor: '',
    badge: '',
    desc: '',
  }))
})

const activeModelId = computed(() => selectedModel.value || displayModels.value[0]?.id || '')
const modelLabel = computed(() => {
  const hit = displayModels.value.find((m) => m.id === activeModelId.value)
  if (hit?.name) return hit.name
  return activeModelId.value.replace(/^deepseek-/, 'DeepSeek ').replace(/^claude-/, 'Claude ')
})
const placeholder = computed(() => props.executing
  ? '可以补充要求，或点击麦克风语音补充…'
  : imageAttachments.value.length ? '例如：帮我核对这张图里的金额和条款…'
    : props.attachments.length ? '想让我怎么处理这些文件？'
      : x.webSearch ? '输入要查找的公开资料主题…' : props.hero ? '问小聚、输入 / 唤起快捷指令，或拖入文件/粘贴截图…' : '继续提问、输入 / 快捷指令，或粘贴截图…')

function formatDuration(sec) {
  const m = String(Math.floor(sec / 60)).padStart(2, '0')
  const s = String(sec % 60).padStart(2, '0')
  return `${m}:${s}`
}

const voiceLabel = computed(() => voice.listening.value ? '停止语音输入' : voice.busy.value ? '取消转写' : '开始语音输入')
function toggleVoice() { voice.toggle() }
function stopVoice() { voice.stop() }
async function chooseAudio(event) {
  const selected = Array.from(event.target.files || [])
  event.target.value = ''
  const session = x.sessionId
  for (const [index, file] of selected.entries()) {
    if (props.disabled || session !== x.sessionId) break
    const ok = await voice.importRecording(file)
    if (!ok || voice.errorMessage.value) {
      if (voice.errorMessage.value && selected.length > 1) {
        voice.errorMessage.value = `第 ${index + 1} 份录音处理停止。${voice.errorMessage.value} 后续录音未处理。`
      }
      break
    }
  }
}
watch(() => x.sessionId, voice.cancel, { flush: 'sync' })
watch(() => x.restoring, value => { if (value) voice.cancel() }, { flush: 'sync' })

function grow() {
  const el = box.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 240) + 'px'
  el.style.overflowY = el.scrollHeight > 240 ? 'auto' : 'hidden'
}
watch(model, () => nextTick(grow))
function chooseImages(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  if (files.length && props.canAttach) emit('files', files)
}
function onKeydown(e) {
  if (e.isComposing) return
  if (slashOpen.value) {
    const list = filteredSlash.value
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      if (list.length) slashIndex.value = (slashIndex.value + 1) % list.length
      return
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault()
      if (list.length) slashIndex.value = (slashIndex.value - 1 + list.length) % list.length
      return
    }
    if ((e.key === 'Enter' && !e.shiftKey) || e.key === 'Tab') {
      if (list.length) {
        e.preventDefault()
        applySlash(list[slashIndex.value] || list[0])
        return
      }
    }
    if (e.key === 'Escape') {
      e.preventDefault()
      slashDismissed.value = true
      return
    }
  }
  if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault()
    send()
  }
}
function send() {
  if (voice.listening.value) { stopVoice(); return }
  if (!voice.busy.value && model.value.trim() && !props.disabled && !x.uploads.length) emit('send')
}
function onDrop(e) { drag.value = false; if (props.canAttach && e.dataTransfer?.files?.length) emit('files', e.dataTransfer.files) }
function onPaste(e) {
  if (!props.canAttach) return
  const stamp = new Date().toTimeString().slice(0, 8).replace(/:/g, '')
  const renameGenericImg = (blob, idx) => {
    if (!blob.type?.startsWith('image/')) return blob
    if (blob.name && !/^image\.[a-z]+$/i.test(blob.name)) return blob
    const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg')
    return new File([blob], `截图_${stamp}${idx ? '_' + idx : ''}.${ext}`, { type: blob.type || 'image/png' })
  }
  const direct = [...(e.clipboardData?.files || [])].map(renameGenericImg)
  const fromItems = []
  if (!direct.length && e.clipboardData?.items) {
    let imgIdx = 0
    for (const item of e.clipboardData.items) {
      if (item.kind !== 'file') continue
      const blob = item.getAsFile()
      if (!blob) continue
      fromItems.push(renameGenericImg(blob, imgIdx++))
    }
  }
  const files = direct.length ? direct : fromItems
  if (files.length) { e.preventDefault(); emit('files', files) }
}
function onOption(c) {
  if (c.thinking) thinking.value = c.thinking
  if (c.model) selectedModel.value = c.model
  emit('options')
}
defineExpose({ closeImport: () => wecomPicker.value?.close(), focus: () => box.value?.focus(), toggleVoice, stopVoice, cancelVoice: voice.cancel })
</script>

<style scoped>
.composer {
  position: relative; display: flex; flex-direction: column; gap: 10px;
  padding: 14px 12px 10px 18px; border: 1px solid #dfdCD4; border-radius: 24px;
  background: var(--jc-surface);
  box-shadow: 0 3px 14px rgba(27, 50, 117, .055);
  transition: border-color .16s, box-shadow .16s;
}
.composer:focus-within {
  border-color: color-mix(in srgb, var(--jc-brand) 50%, var(--jc-line));
  box-shadow: 0 4px 18px rgba(27, 50, 117, .1);
}
.composer.recording {
  border-color: #d64545;
  box-shadow: 0 4px 18px rgba(214, 69, 69, .14);
}
.composer.large textarea { min-height: 52px; }

.voice-bar {
  display: flex; align-items: center; gap: 10px; padding: 7px 10px 7px 12px;
  border-radius: 12px; background: #fdf2f2; border: 1px solid #f5cfcf;
  color: #a63d32; font-size: 12.5px;
}
.voice-waves { display: inline-flex; align-items: center; gap: 2.5px; height: 18px; flex-shrink: 0; }
.voice-waves i { width: 2.5px; height: 6px; border-radius: 2px; background: #d64545; transition: height .09s ease; }
.voice-waves:not(.dynamic) i { animation: wave 1s ease-in-out infinite; }
.voice-countdown { flex-shrink: 0; font-size: 11.5px; color: #a63d32; padding: 1px 6px; border-radius: 999px; background: rgba(214, 69, 69, .1); }
.voice-countdown.urgent { background: #d64545; color: #fff; font-weight: 600; }
.voice-meta-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; margin: -5px 0 0; }
.voice-meta-row .voice-help { margin: 0; }
.voice-silence { color: var(--jc-warn); font-size: 12px; font-weight: 500; }
.voice-auto-toggle { display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--jc-ink-3); cursor: pointer; user-select: none; }
.voice-auto-toggle input { accent-color: var(--jc-brand); margin: 0; cursor: pointer; }

/* U11 图片附件缩略图网格 */
.img-strip { display: flex; flex-wrap: wrap; gap: 8px; max-height: 110px; overflow-y: auto; }
.img-tile {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 72px;
  border-radius: 10px;
  border: 1px solid var(--jc-line);
  background: var(--jc-surface-2);
  overflow: hidden;
}
.img-open {
  display: block;
  width: 72px;
  height: 54px;
  padding: 0;
  border: 0;
  background: #f0f2f7;
  cursor: pointer;
  overflow: hidden;
}
.img-open img { width: 100%; height: 100%; object-fit: cover; display: block; }
.img-fallback { display: grid; place-items: center; height: 100%; padding: 4px; font-size: 10px; color: var(--jc-ink-3); }
.img-name {
  padding: 2px 5px;
  font-size: 10px;
  color: var(--jc-ink-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.img-del {
  position: absolute;
  top: 3px;
  right: 3px;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 50%;
  background: rgba(24, 30, 46, .72);
  color: #fff;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
}
.img-del:hover { background: #a63d32; }

/* U15 `/` 斜杠快捷指令浮层（欢迎页大输入框向下弹出，对话底部输入框向上弹出） */
.slash-menu {
  position: absolute;
  left: 0;
  right: 0;
  bottom: calc(100% + 8px);
  z-index: 30;
  border: 1px solid var(--jc-line);
  border-radius: 14px;
  background: var(--jc-surface);
  box-shadow: 0 12px 32px rgba(27, 50, 117, .14);
  overflow: hidden;
}
.composer.large .slash-menu {
  top: calc(100% + 8px);
  bottom: auto;
}
.slash-hd {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 8px 12px;
  border-bottom: 1px solid var(--jc-line-2);
  background: var(--jc-surface-2);
}
.slash-title { font-size: 12px; font-weight: 600; color: var(--jc-brand); }
.slash-cats { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; flex: 1; }
.slash-cat {
  padding: 2px 8px;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}
.slash-cat.on { background: var(--jc-brand-50); color: var(--jc-brand); font-weight: 500; }
.slash-mgr-btn {
  border: 1px solid var(--jc-line);
  border-radius: 6px;
  background: var(--jc-surface);
  color: var(--jc-brand);
  font: inherit;
  font-size: 11.5px;
  padding: 3px 8px;
  cursor: pointer;
}
.slash-mgr-btn:hover { border-color: var(--jc-brand); background: var(--jc-brand-50); }
.slash-items {
  max-height: 230px;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.slash-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 7px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  font: inherit;
  cursor: pointer;
}
.slash-item.active, .slash-item:hover { background: var(--jc-brand-50); }
.sl-cmd {
  flex-shrink: 0;
  min-width: 72px;
  padding: 2px 7px;
  border-radius: 5px;
  background: #eef2fa;
  color: var(--jc-brand);
  font-size: 12px;
  font-weight: 600;
}
.sl-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 1px; }
.sl-main b { font-size: 13px; font-weight: 500; color: var(--jc-ink); }
.sl-main small { font-size: 11.5px; color: var(--jc-ink-3); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sl-cat { flex-shrink: 0; font-size: 11px; color: var(--jc-ink-3); }
.slash-empty { margin: 12px 0; text-align: center; font-size: 12px; color: var(--jc-ink-3); }
.slash-ft {
  padding: 5px 12px;
  border-top: 1px solid var(--jc-line-2);
  background: var(--jc-surface-2);
  font-size: 11px;
  color: var(--jc-ink-3);
}
.voice-waves i:nth-child(2) { animation-delay: .15s; }
.voice-waves i:nth-child(3) { animation-delay: .3s; }
.voice-waves i:nth-child(4) { animation-delay: .45s; }
@keyframes wave { 0%, 100% { height: 5px; opacity: .55; } 50% { height: 14px; opacity: 1; } }
.voice-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.voice-cancel { flex-shrink: 0; padding: 4px; border: none; background: none; color: inherit; font: inherit; cursor: pointer; }
.voice-help { margin: -5px 0 0; color: var(--jc-ink-3); font-size: 12px; }
.voice-notice {
  display: grid; grid-template-columns: minmax(0, 1fr) 24px; gap: 6px; padding: 10px 12px; font-size: 13px;
  line-height: 1.5; color: var(--jc-ink-2); background: var(--jc-surface-2); border-radius: 12px; overflow-wrap: anywhere;
}
.voice-notice div { grid-column: 1 / -1; display: flex; flex-wrap: wrap; gap: 6px 15px; }
.voice-notice button { background: none; border: none; padding: 2px 0; color: var(--jc-brand); font: inherit; cursor: pointer; }
.voice-notice > button { align-self: start; font-size: 19px; line-height: 1; color: var(--jc-ink-3); }
.voice-bar .spin { flex-shrink: 0; }
.voice-done {
  flex-shrink: 0; padding: 3px 10px; border: 0; border-radius: 999px;
  background: #d64545; color: #fff; font: inherit; font-size: 11.5px; cursor: pointer;
}
.voice-done:hover { background: #b93636; }

textarea {
  width: 100%; min-height: 26px; overflow-y: hidden; max-height: 240px; padding: 4px 2px 0;
  border: 0; outline: none; resize: none; background: transparent; color: var(--jc-ink);
  font: inherit; font-size: 15px; line-height: 1.6;
}
textarea::placeholder { color: var(--jc-ink-3); }
.bar { container: tools / inline-size; display: flex; flex-wrap: wrap; align-items: center; gap: 5px; min-width: 0; }
.sp { flex: 1; }
.tool, .chip {
  display: inline-flex; align-items: center; gap: 5px; height: 32px; border: 0;
  background: transparent; color: var(--jc-ink-2); border-radius: 9px; font: inherit; font-size: 12px; cursor: pointer;
}
.tool { min-width: 32px; padding: 0 7px; flex-shrink: 0; justify-content: center; }
.scope-pair { display: flex; gap: 5px; flex: none; }
.search-btn { white-space: nowrap; background: #f5f7fb; }
.search-btn[aria-pressed="true"]::after { content: ''; width: 5px; height: 5px; border-radius: 50%; background: currentColor; }
.search-btn[aria-pressed="true"] {
  color: var(--jc-brand); background: #eaf0fb; box-shadow: inset 0 0 0 1px #d0dcf1;
}
.search-note { margin: -3px 0 0; font-size: 12px; line-height: 1.5; color: var(--jc-ink-2); }
@container tools (max-width: 510px) {
  .thinking { display: none; }
}
@container tools (max-width: 398px) {
  .scope-pair { order: -1; flex-basis: 100%; }
}
@container tools (max-width: 290px) {
  .search-btn { padding: 0 5px; }
}
.voice-btn.active {
  background: #fdf2f2; color: #d64545; padding: 0 10px;
  box-shadow: inset 0 0 0 1px #f2bcbc;
}
.chip {
  padding: 0 9px; max-width: 100%; min-width: 0;
  background: var(--jc-surface-2); border: 1px solid var(--jc-line-2);
}
.model-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--jc-up); flex-shrink: 0; }
.bar :deep(.el-dropdown) { min-width: 0; max-width: calc(100% - 125px); }
@container tools (min-width: 399px) {
  .bar:has(.business-switch) :deep(.el-dropdown) { max-width: calc(100% - 312px); }
}
.model-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; color: var(--jc-ink); }
.thinking { padding-left: 7px; margin-left: 2px; border-left: 1px solid var(--jc-line); color: var(--jc-ink-3); white-space: nowrap; }
.chip svg { flex-shrink: 0; }
.tool:hover:not(:disabled), .chip:hover:not(:disabled) { background: var(--jc-brand-50); color: var(--jc-brand); border-color: color-mix(in srgb, var(--jc-brand) 25%, var(--jc-line)); }
.voice-btn.active:hover:not(:disabled) { background: #fbe4e4; color: #b93636; }
.tool:disabled, .chip:disabled { opacity: .45; cursor: not-allowed; }
.send {
  flex-shrink: 0; display: grid; place-items: center; width: 34px; height: 34px;
  border: 0; border-radius: 50%; background: var(--jc-brand); color: #fff; cursor: pointer;
  transition: opacity .15s, transform .1s, background .15s;
}
.send:hover:not(:disabled) { background: var(--jc-brand-600); }
.send:disabled { background: #ececec; color: #aaa; cursor: not-allowed; }
.send:not(:disabled):active { transform: scale(.94); }
.send.stop { background: var(--jc-ink); }
.sq { width: 10px; height: 10px; border-radius: 2px; background: #fff; }
.file-origins { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; margin-top: -5px; }
.upload-progress { max-height: 90px; overflow-y: auto; font-size: 12px; }
.upload-progress div { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 3px; overflow-wrap: anywhere; }
.upload-progress span { flex: 1; }
.upload-progress button { border: 0; padding: 3px; color: var(--jc-brand); background: none; cursor: pointer; }
.upload-progress small, .file small { color: #536581; flex: none; }
.files { max-height: 106px; overflow-y: auto; display: flex; flex-wrap: wrap; gap: 6px; }
.file { display: inline-flex; align-items: center; gap: 5px; max-width: min(240px, 100%); padding: 4px 6px 4px 8px; border: 1px solid var(--jc-line-2); border-radius: 8px; background: var(--jc-surface-2); color: var(--jc-ink-2); font-size: 12px; }
.citation { display: flex; gap: 6px; align-items: center; background: #eef3fc; padding: 6px 10px; border-left: 2px solid var(--jc-brand); border-radius: 5px; }
.citation button { border: 0; background: none; padding: 0; font: inherit; color: var(--jc-brand); font-size: 12px; cursor: pointer; }
.citation button:first-child { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; text-align: left; }
.citation button:last-child { font-size: 16px; }
.file-prompts { display: flex; flex-wrap: wrap; gap: 6px; }
.file-prompts button { background: #f1f4fb; border: 0; border-radius: 7px; color: var(--jc-brand); padding: 5px 10px; font: inherit; font-size: 12px; cursor: pointer; }
.file-prompts button:hover { background: #e2e9fa; }
.file button.fn { overflow: hidden; color: var(--jc-brand); font-size: 12px; line-height: 1.6; white-space: nowrap; text-overflow: ellipsis; }
.file button { border: 0; background: transparent; color: var(--jc-ink-3); cursor: pointer; font-size: 14px; line-height: 1; padding: 0 2px; }
.drop { position: absolute; inset: 0; display: grid; place-items: center; border: 1.5px dashed var(--jc-brand); border-radius: 24px; background: color-mix(in srgb, var(--jc-brand-50) 88%, transparent); color: var(--jc-brand); font-size: 14px; pointer-events: none; }
.spin { width: 14px; height: 14px; border: 1.6px solid var(--jc-line); border-top-color: var(--jc-brand); border-radius: 50%; animation: spin .8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.menu-sec-hd { padding: 6px 14px 4px; font-size: 11px; font-weight: 600; color: var(--jc-ink-3); letter-spacing: .04em; }
.menu-sec-hd.divided { margin-top: 4px; padding-top: 8px; border-top: 1px solid var(--jc-line-2); }
.think-opt { display: flex; align-items: center; justify-content: space-between; width: 100%; gap: 14px; }
.model-opt { display: flex; flex-direction: column; gap: 2px; padding: 2px 0; max-width: 310px; }
.model-opt-top { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.model-opt-top b { font-size: 13px; font-weight: 600; }
.m-badge { padding: 0 6px; border-radius: 4px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 10.5px; line-height: 18px; }
.m-vendor { color: var(--jc-ink-3); font-size: 11px; margin-left: auto; }
.m-desc { color: var(--jc-ink-3); font-size: 11px; line-height: 1.4; white-space: normal; }
:deep(.on) { color: var(--jc-brand); font-weight: 500; background: color-mix(in srgb, var(--jc-brand-50) 60%, transparent); }
.hint { color: var(--jc-ink-3); font-size: 11px; }

@media (max-width: 640px) {
  textarea { font-size: 16px; }
  .thinking { display: none; }
  .bar:has(.stop + .send) :deep(.el-dropdown) { max-width: calc(100% - 159px); }
  .chip { padding: 0 6px; }
  .composer { padding: 12px 10px 9px 14px; border-radius: 22px; }
}
@media (prefers-reduced-motion: reduce) {
  .voice-waves i, .spin { animation: none; }
}
</style>
