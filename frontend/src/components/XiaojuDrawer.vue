<!-- 全局小聚智能副驾抽屉：任意工作台页面随时滑出，感知当前页面上下文，支持流式思考、图表报表、确认单、语音输入与一键进全屏 -->
<template>
  <el-drawer
    v-model="visible"
    direction="rtl"
    size="min(620px, 100vw)"
    :with-header="false"
    :close-on-press-escape="!panelOpen"
    append-to-body
    class="xiaoju-copilot-drawer"
  >
    <div class="dr-shell">
      <header class="dr-hd">
        <div class="dr-brand">
          <XiaojuMark :size="21" />
          <div class="dr-brand-text">
            <div class="dr-brand-row">
              <b>小聚</b>
              <span v-if="pageTitle" class="dr-ctx">{{ pageTitle }}</span>
            </div>
            <small>{{ currentModelName }} · 按当前账号权限办事</small>
          </div>
        </div>
        <div class="dr-actions">
          <KnowledgeShare v-if="auth.hasMenu('kb')" v-slot="{open}" from-chat
          :ask-disabled="busy || !!input.trim() || !!attachments.length || !!x.reference.value" @ask="askShared">
          <button type="button" class="dr-btn share-entry" title="跨部门申请" aria-label="跨部门申请" @click="open()">
            <el-icon><Connection /></el-icon><span>跨部门申请</span>
          </button>
        </KnowledgeShare>
          <button v-if="automaticMode" type="button" class="dr-btn mem-btn" :title="useMemory ? '个人长期记忆已启用（点击管理）' : '个人长期记忆已暂停（点击管理）'" aria-label="个人长期记忆" @click="memoryDrawerOpen = true">
            <i class="mem-dot" :class="{ on: useMemory }" aria-hidden="true" /><span>记忆</span>
          </button>
          <button type="button" class="dr-icon" title="对话文件" aria-label="对话文件" @click="x.openPreview()"><el-icon :size="17"><FolderOpened /></el-icon></button>
          <el-tooltip content="进入全屏小聚工作台（保留当前对话）" placement="bottom">
            <button type="button" class="dr-btn" aria-label="全屏" :disabled="chatting || uploading" @click="goFullScreen">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8V4h4M16 8V4h-4M4 12v4h4M16 12v4h-4" /></svg>
              <span>全屏</span>
            </button>
          </el-tooltip>
          <el-tooltip content="新对话" placement="bottom">
            <button type="button" class="dr-icon" :disabled="busy" aria-label="新对话" @click="composer?.cancelVoice(); newConversation()">
              <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M10 4.5v11M4.5 10h11" /></svg>
            </button>
          </el-tooltip>
          <button type="button" class="dr-icon" aria-label="关闭小聚副驾" @click="visible = false">
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" /></svg>
          </button>
        </div>
      </header>

      <!-- 紧凑专家切换胶囊 -->
      <PersonaBar
        v-if="automaticMode"
        v-model="selectedPersonaId"
        mode="compact"
        :disabled="composerBusy"
        @select="onSelectPersona"
      />

      <!-- 当前页面上下文快捷分析芯片 -->
      <div v-if="messages.length === 0 && !attachments.length && (automaticMode || rosterOnly)" class="dr-chips">
        <button
          v-for="chip in contextChips"
          :key="chip.title"
          type="button"
          class="dr-chip"
          :disabled="busy"
          @click="fillBusinessPrompt(chip.text, !chip.personal)"
        >
          {{ chip.title }}
        </button>
      </div>

      <!-- 对话流 -->
      <div ref="scrollArea" class="dr-feed" @scroll="trackPosition">
        <div v-if="loadError" class="dr-empty">
          <p>暂时无法连接小聚服务。</p>
          <el-button size="small" @click="loadCatalog">重新连接</el-button>
        </div>

        <div v-else-if="!messages.length && !chatting && !execution" class="dr-welcome">
          <div class="dr-welcome-icon"><XiaojuMark :size="42" /></div>
          <h3>你好，{{ firstName }}</h3>
          <p v-if="automaticMode">你可以处理「{{ pageTitle }}」里的业务，也可以查资料、写方案或分析自己的文件。</p>
          <p v-else-if="rosterOnly">当前可在本地核对员工档案，请添加登记表或填写资料。</p>
          <p v-else>当前可查询工作台入口和系统连接。</p>
          <IndependentActions v-if="automaticMode && !attachments.length" @focus-input="focusInput" />
          <div v-if="automaticMode" class="dr-start">
            <button type="button" class="dr-btn" :disabled="composerBusy" @click="businessMenu = true">能办什么</button>
            <button type="button" class="dr-btn" :disabled="busy" @click="businessInput?.click()">选择文件</button>
          </div>
        </div>

        <template v-for="(m, i) in messages" :key="i">
          <p v-if="m.role === 'user' && m.text === x.continuation" class="resume-note">已确认上一步，继续办理</p>
          <div v-else-if="m.role === 'user'" class="dr-turn user">
            <div class="dr-bubble">{{ m.text }}</div>
            <FileCards v-if="m.attachments?.length" :files="m.attachments.map(uploadFile)" right />
          </div>
          <article v-else class="dr-turn ai">
            <div class="dr-signature"><XiaojuMark :size="17" />小聚</div>
            <ProcessBlock v-if="taskFor(m)" :task="taskFor(m)" :live="false" :labels="STATE_LABELS">
              <ThinkingBlock v-if="taskFor(m)?.thinking" :thinking="taskFor(m).thinking" />
              <TaskExtras :task="taskFor(m)" part="outcomes" compact />
            </ProcessBlock>
            <p v-if="m.shared_read_only || taskFor(m)?.shared_read_only" class="shared-text" data-audit-private>{{ x.readable.value ? taskFor(m)?.message || m.text : '当前授权未能核实，已隐藏跨部门回复。' }}</p>
                  <ReplyContent v-else :text="taskFor(m)?.message || m.text" />
            <WebSources :sources="taskFor(m)?.web_sources ?? m.web_sources" />
            <TaskExtras v-if="taskFor(m)" :task="taskFor(m)" compact />
            <div v-if="visibleLinks(m).length" class="dr-links">
              <button v-for="l in visibleLinks(m)" :key="l.path" type="button" @click="jumpPage(l.path)">{{ l.label }} →</button>
            </div>
            <ReplyTools v-if="!m.shared_read_only && !taskFor(m)?.shared_read_only" :message="m" :last="i === messages.length - 1" @focus-input="focusInput" />
          </article>
        </template>

        <article v-if="liveTurn" class="dr-turn ai">
          <div class="dr-signature"><XiaojuMark :size="17" />小聚</div>
          <ProcessBlock v-if="execution" :task="execution" :live="executing" :poll-error="pollError" :labels="STATE_LABELS">
            <ThinkingBlock v-if="execution.partial_thinking" :thinking="execution.partial_thinking" :active="executing && !execution.partial_text" />
            <TaskExtras :task="x.visibleTask(execution)" part="outcomes" compact />
          </ProcessBlock>
          <ReplyContent v-if="execution?.partial_text" :text="execution.partial_text" streaming />
          <div v-else-if="chatting && !execution" class="dr-typing"><i /></div>
          <WebSources :sources="execution?.web_sources" />
          <TaskExtras v-if="execution" :task="x.visibleTask(execution)" compact />
        </article>
      </div>

      <!-- 底部输入区（含 7 模型切换 + 思考深度 + 语音输入 + 上传附件） -->
      <footer class="dr-foot">
        <Composer
          ref="composer"
          v-model="input"
          v-model:selected-model="selectedModel"
          v-model:thinking="selectedThinking"
          :attachments="attachments"
          :models="catalog.runtime?.models || []"
          :model-catalog="catalog.runtime?.model_catalog || []"
          :disabled="composerBusy"
          :executing="executing"
          :uploading="uploading"
          :can-attach="!!(automaticMode || rosterOnly) && !busy && !x.restricted.value"
          @send="send"
          @stop="cancelExecution"
          @attach="businessInput?.click()"
          @files="uploadFiles"
          @remove="removeAttachment"
          @options="saveConversationOptions"
        />
        <input ref="businessInput" type="file" accept=".xlsx,.xls,.csv,.tsv,.doc,.docx,.ppt,.pptx,.pdf,.txt,.md,.png,.jpg,.jpeg,.webp,.gif" multiple hidden @change="uploadBusinessFiles" />
      </footer>
      <BusinessMenu v-model="businessMenu" :from="route.fullPath" :access="catalog.access" @pick="fillBusinessPrompt" />
      <PreviewPane v-if="panelOpen && visible" overlay @focus-input="focusInput" />
      <MemoryDrawer v-model="memoryDrawerOpen" v-model:enabled="useMemory" />
      <WikiCompileDialog :target="wikiCompileTarget" @close="x.openWikiCompile(null)" @confirm-submit="submitWikiCompile" />
    </div>
  </el-drawer>
</template>

<script setup>
import KnowledgeShare from '@/components/KnowledgeShare.vue'
import { Connection } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { computed, nextTick, onBeforeUnmount, provide, reactive, ref, toRefs, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { FolderOpened } from '@element-plus/icons-vue'
import { uploadFile } from '@/composables/useXiaojuFiles'
import PreviewPane from '@/views/xiaoju/PreviewPane.vue'
import ReplyTools from '@/views/xiaoju/ReplyTools.vue'
import FileCards from '@/views/xiaoju/FileCards.vue'
import { useXiaoju } from '@/composables/useXiaoju'
import Composer from '@/views/xiaoju/Composer.vue'
import ProcessBlock from '@/views/xiaoju/ProcessBlock.vue'
import ThinkingBlock from '@/views/xiaoju/ThinkingBlock.vue'
import WebSources from '@/views/xiaoju/WebSources.vue'
import TaskExtras from '@/views/xiaoju/TaskExtras.vue'
import ReplyContent from '@/views/xiaoju/ReplyContent.vue'
import XiaojuMark from '@/views/xiaoju/XiaojuMark.vue'
import BusinessMenu from '@/views/xiaoju/BusinessMenu.vue'
import IndependentActions from '@/views/xiaoju/IndependentActions.vue'
import PersonaBar from '@/components/xiaoju/PersonaBar.vue'
import MemoryDrawer from '@/components/xiaoju/MemoryDrawer.vue'
import WikiCompileDialog from '@/components/xiaoju/WikiCompileDialog.vue'
import { canOpenPage, officeSubject, quickActions } from '@/views/xiaoju/quickActions'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const assistant = useAssistant()

const x = useXiaoju()
provide('xiaoju', reactive(x))
const {
  catalog, loadError, chatting, executing, execution, pollError, uploading, attachments, businessInput,
  automaticMode, rosterOnly, STATE_LABELS, busy, input, messages, sessionId, selectedModel, selectedThinking,
  useMemory, selectedPersonaId, selectedPersona, wikiCompileTarget,
  composerBusy, scrollArea, panelOpen, fromPage,
} = toRefs(reactive(x))
const {
  loadCatalog, ask, newConversation, saveConversationOptions, cancelExecution, uploadFiles,
  removeAttachment, uploadBusinessFiles, dispose, init, taskFor,
} = x

const composer = ref(null)
const initialized = ref(false)
const visible = computed({
  get: () => assistant.drawerOpen,
  set: (v) => { assistant.drawerOpen = v },
})
const pageTitle = computed(() => route.meta?.title || '工作台')
const firstName = computed(() => auth.profile?.name || '同事')
const currentModelName = computed(() => {
  const list = catalog.value.runtime?.model_catalog || []
  const hit = list.find((m) => m.id === selectedModel.value)
  return hit?.name || selectedModel.value || catalog.value.runtime?.model || 'DeepSeek'
})

const businessMenu = ref(false)
const memoryDrawerOpen = ref(false)
const visibleLinks = m => (x.readable.value ? taskFor(m)?.links || m.links || [] : []).filter(link => canOpenPage(auth, router, link.path))
const contextChips = computed(() => quickActions(auth, catalog.value, route.fullPath, true))
function askShared(prompt) {
  if (busy.value || !auth.hasMenu('kb') || input.value.trim() || attachments.value.length || x.reference.value) return
  newConversation()
  if (input.value.trim() || attachments.value.length || x.reference.value) {
    ElMessage.info('请先处理新对话中的草稿，再打开授权资料。')
    return
  }
  x.webSearch.value = false
  x.businessEnabled.value = true
  input.value = prompt
  focusInput()
}
function fillBusinessPrompt(prompt, business = true) {
  x.webSearch.value = false
  x.businessEnabled.value = business
  const topic = officeSubject(input.value).trim()
  input.value = topic ? `${topic}\n${prompt}` : prompt
  focusInput()
}
function onSelectPersona(persona) {
  selectedPersona.value = persona || null
  if (!persona) return
  if (persona.thinking && ['off', 'medium', 'high'].includes(persona.thinking)) {
    selectedThinking.value = persona.thinking
  }
  if (!x.restricted.value) {
    if (typeof persona.business_enabled === 'boolean') x.businessEnabled.value = persona.business_enabled
    if (typeof persona.web_search === 'boolean') x.webSearch.value = persona.web_search
  }
}
function submitWikiCompile(payload) {
  if (!payload?.prompt) return
  fromPage.value = route.fullPath
  x.webSearch.value = false
  x.businessEnabled.value = true
  ask(payload.prompt, false, 'prompt', true)
}

function focusInput() { nextTick(() => composer.value?.focus()) }

const liveTurn = computed(() => (chatting.value || executing.value || execution.value) &&
  !(execution.value && messages.value.some((m) => m.role === 'assistant' && m.task_id === execution.value.id)) &&
  messages.value[messages.value.length - 1]?.role === 'user')

function send() {
  fromPage.value = route.fullPath
  ask()
  nextTick(() => composer.value?.focus())
}
function jumpPage(path) { visible.value = false; router.push(path) }
function goFullScreen() {
  composer.value?.cancelVoice()
  const sid = sessionId.value
  const from = route.fullPath
  assistant.draftTransfer = {
    account: auth.profile?.id, sessionId: sid, text: input.value, webSearch: x.webSearch.value, businessEnabled: x.businessEnabled.value, attachments: [...attachments.value],
    reference: x.reference.value, model: selectedModel.value, thinking: selectedThinking.value, personaId: selectedPersonaId.value,
  }
  visible.value = false
  router.push(sid ? { name: 'xiaoju', params: { id: sid }, query: { from } } : { name: 'xiaoju', query: { from } })
}

watch(visible, async (open) => {
  if (!open) { businessMenu.value = false; composer.value?.cancelVoice(); composer.value?.closeImport(); x.closePreview(); return }
  fromPage.value = route.fullPath
  if (!initialized.value) {
    initialized.value = true
    await init('', true)
  } else {
    loadCatalog().catch(() => {})
  }
  if (assistant.drawerPrompt) {
    const q = assistant.drawerPrompt
    assistant.drawerPrompt = ''
    await ask(q, false, 'prompt', true)
  }
  focusInput()
}, { immediate: true })

const pinned = ref(true)
function trackPosition() {
  const el = scrollArea.value
  if (el) pinned.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}
watch(() => auth.profile?.id, (id, old) => {
  if (old && id !== old) { visible.value = false; dispose(); initialized.value = false }
})
watch(() => route.fullPath, (p) => { fromPage.value = p })
watch(() => [messages.value.length, execution.value?.partial_text, execution.value?.partial_thinking, execution.value?.artifacts?.length], () => {
  nextTick(() => { if (pinned.value && scrollArea.value) scrollArea.value.scrollTop = scrollArea.value.scrollHeight })
})
onBeforeUnmount(() => dispose())
</script>

<style scoped>
.resume-note { font-size: 12px; text-align: center; color: var(--jc-ink-3); margin: 10px 0 20px; }
.dr-shell { position: relative; display: flex; flex-direction: column; height: 100%; background: #fff; color: var(--jc-ink); }
.dr-hd {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 13px 16px; border-bottom: 1px solid var(--jc-line-2);
  background: linear-gradient(180deg, #f8f7f3, #ffffff);
}
.dr-brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
.dr-brand-text { min-width: 0; }
.dr-brand-row { display: flex; align-items: center; gap: 7px; }
.dr-brand-row b { font-size: 14.5px; font-weight: 600; color: var(--jc-ink); }
.dr-ctx {
  padding: 1px 8px; border-radius: 999px; background: var(--jc-brand-50);
  color: var(--jc-brand); font-size: 11px; font-weight: 500; white-space: nowrap;
}
.dr-brand-text small { display: block; margin-top: 2px; color: var(--jc-ink-3); font-size: 11.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dr-actions { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.dr-btn {
  display: inline-flex; align-items: center; gap: 4px; height: 30px; padding: 0 10px;
  border: 1px solid var(--jc-line); border-radius: 8px; background: var(--jc-surface);
  color: var(--jc-ink-2); font: inherit; font-size: 12px; cursor: pointer;
}
.dr-btn:hover { border-color: var(--jc-brand); color: var(--jc-brand); }
.dr-icon {
  display: grid; place-items: center; width: 30px; height: 30px; border: 0;
  border-radius: 8px; background: transparent; color: var(--jc-ink-3); cursor: pointer;
}
.dr-icon:hover:not(:disabled) { background: var(--jc-surface-2); color: var(--jc-ink); }
.dr-icon:disabled { opacity: .4; cursor: not-allowed; }

.dr-chips {
  display: flex; flex-wrap: wrap; gap: 6px; padding: 10px 16px;
  border-bottom: 1px solid var(--jc-line-2); background: #faf9f6;
}
.dr-chip {
  padding: 5px 11px; border: 1px solid var(--jc-line); border-radius: 999px;
  background: var(--jc-surface); color: var(--jc-ink-2); font: inherit; font-size: 12px;
  cursor: pointer; transition: all .14s ease;
}
.dr-chip:hover:not(:disabled) { border-color: var(--jc-brand); color: var(--jc-brand); background: var(--jc-brand-50); }
.dr-chip:disabled { opacity: .5; cursor: not-allowed; }

.dr-feed {
  flex: 1; min-height: 0; overflow-y: auto; padding: 18px 18px 24px;
  display: flex; flex-direction: column; gap: 18px; scrollbar-width: thin;
}
.dr-empty { padding: 48px 16px; text-align: center; color: var(--jc-ink-3); }
.dr-welcome {
  margin: auto 0; padding: 24px 0;
  text-align: center;
}
.dr-welcome .independent-actions { justify-content: center; margin-bottom: 14px; }
.dr-start { display: flex; justify-content: center; flex-wrap: wrap; gap: 8px; }
.dr-welcome-icon { margin-bottom: 14px; }
.dr-ctx { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.dr-brand-row b { flex: none; }
.dr-welcome h3 { margin: 0 0 8px; font-size: 18px; font-weight: 600; }
.dr-welcome p { margin: 0 auto 14px; max-width: 440px; color: var(--jc-ink-2); font-size: 13.5px; line-height: 1.7; }
.dr-turn.user { display: flex; flex-direction: column; align-items: flex-end; }
.dr-signature { display: flex; align-items: center; gap: 6px; color: var(--jc-brand); margin-bottom: 10px; font-size: 14px; font-weight: 600; }
.dr-bubble {
  max-width: 86%; padding: 10px 15px; border-radius: 18px 18px 4px 18px;
  background: #eef2f8; color: var(--jc-ink); font-size: 14.5px; line-height: 1.65;
  white-space: pre-wrap; overflow-wrap: anywhere;
}
.dr-turn.ai { min-width: 0; flex: none; }
.dr-turn.ai :deep(.md) { font-size: 14.5px; line-height: 1.72; }
.dr-typing { display: flex; padding: 8px 0; }
.dr-typing i { width: 8px; height: 8px; border-radius: 50%; background: var(--jc-brand); animation: pulse 1.2s infinite; }
@keyframes pulse { 50% { opacity: .35; } }
.dr-links { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.dr-links button {
  padding: 5px 11px; border: 1px solid var(--jc-line); border-radius: 999px;
  background: var(--jc-surface); color: var(--jc-ink-2); font: inherit; font-size: 12px; cursor: pointer;
}
.dr-links button:hover { border-color: var(--jc-brand); color: var(--jc-brand); }
.dr-foot {
  flex-shrink: 0; padding: 12px 14px max(14px, env(safe-area-inset-bottom));
  border-top: 1px solid var(--jc-line-2); background: #fff;
}
.shared-text { white-space:pre-wrap; line-height:1.8; overflow-wrap:anywhere; margin:0; }
.share-entry { flex:none; color:var(--jc-brand); }
.mem-dot { width: 7px; height: 7px; border-radius: 50%; background: #aeb7c6; flex-shrink: 0; }
.mem-dot.on { background: var(--jc-up); }
@media(max-width:480px) { .dr-hd { padding:10px 9px; gap:6px; } .dr-actions { gap:2px; }
  .dr-actions .dr-btn { padding-inline:6px; }
  .dr-actions .dr-btn:not(.share-entry) span { display:none; }
  .share-entry .el-icon { display:none; }
}
@media(max-width:365px) { .dr-brand small, .dr-brand .dr-ctx, .dr-brand .dr-brand-text { display:none; } }
</style>
<style>
.xiaoju-copilot-drawer .el-drawer__body { padding: 0 !important; overflow: hidden; }
</style>
