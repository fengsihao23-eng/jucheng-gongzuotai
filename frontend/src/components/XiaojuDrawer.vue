<!-- 全局小聚智能副驾抽屉：任意工作台页面随时滑出，感知当前页面上下文，支持流式思考、图表报表、确认单、语音输入与一键进全屏 -->
<template>
  <el-drawer
    v-model="visible"
    direction="rtl"
    :size="drawerWidth"
    :with-header="false"
    append-to-body
    class="xiaoju-copilot-drawer"
  >
    <div class="dr-shell">
      <header class="dr-hd">
        <div class="dr-brand">
          <span class="dr-mark"><XiaojuMark :size="16" /></span>
          <div class="dr-brand-text">
            <div class="dr-brand-row">
              <b>小聚智能副驾</b>
              <span v-if="pageTitle" class="dr-ctx">{{ pageTitle }}</span>
            </div>
            <small>{{ currentModelName }} · 按当前账号权限办事</small>
          </div>
        </div>
        <div class="dr-actions">
          <el-tooltip content="进入全屏小聚工作台（保留当前对话）" placement="bottom">
            <button type="button" class="dr-btn" @click="goFullScreen">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8V4h4M16 8V4h-4M4 12v4h4M16 12v4h-4" /></svg>
              <span>全屏</span>
            </button>
          </el-tooltip>
          <el-tooltip content="新对话" placement="bottom">
            <button type="button" class="dr-icon" :disabled="busy" aria-label="新对话" @click="newConversation">
              <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M10 4.5v11M4.5 10h11" /></svg>
            </button>
          </el-tooltip>
          <button type="button" class="dr-icon" aria-label="关闭小聚副驾" @click="visible = false">
            <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" /></svg>
          </button>
        </div>
      </header>

      <!-- 当前页面上下文快捷分析芯片 -->
      <div class="dr-chips">
        <button
          v-for="chip in contextChips"
          :key="chip.label"
          type="button"
          class="dr-chip"
          :disabled="busy"
          @click="ask(chip.prompt)"
        >
          {{ chip.label }}
        </button>
      </div>

      <!-- 对话流 -->
      <div ref="scrollArea" class="dr-feed">
        <div v-if="loadError" class="dr-empty">
          <p>暂时无法连接小聚服务。</p>
          <el-button size="small" @click="loadCatalog">重新连接</el-button>
        </div>

        <div v-else-if="!messages.length && !chatting && !execution" class="dr-welcome">
          <div class="dr-welcome-icon"><XiaojuMark :size="24" /></div>
          <h3>你好，{{ firstName }}</h3>
          <p>我已同步当前「<strong>{{ pageTitle || '工作台' }}</strong>」上下文。你可以直接打字或点击麦克风<strong>语音提问</strong>——查数画图、出 KPI 报表、登记跟进或准备业务执行单。</p>
          <div class="dr-welcome-tags">
            <span>7 款旗舰模型热切换</span>
            <span>交互式图表与 CSV 报表</span>
            <span>重要操作人工确认</span>
            <span>实时语音输入</span>
          </div>
        </div>

        <template v-for="(m, i) in messages" :key="i">
          <div v-if="m.role === 'user'" class="dr-turn user">
            <div class="dr-bubble">{{ m.text }}</div>
          </div>
          <article v-else class="dr-turn ai">
            <ThinkingBlock v-if="taskFor(m)?.thinking" :thinking="taskFor(m).thinking" :active="false" />
            <ProcessBlock v-if="taskFor(m)" :task="taskFor(m)" :live="false" :labels="STATE_LABELS">
              <TaskExtras :task="taskFor(m)" part="outcomes" compact />
            </ProcessBlock>
            <ReplyContent :text="m.text" />
            <TaskExtras v-if="taskFor(m)" :task="taskFor(m)" compact />
            <div v-if="m.links?.length" class="dr-links">
              <button v-for="l in m.links" :key="l.path" type="button" @click="jumpPage(l.path)">{{ l.label }} →</button>
            </div>
          </article>
        </template>

        <article v-if="liveTurn" class="dr-turn ai">
          <ThinkingBlock
            v-if="execution?.partial_thinking"
            :thinking="execution.partial_thinking"
            :active="executing && !execution?.partial_text"
          />
          <ProcessBlock v-if="execution" :task="execution" :live="executing" :poll-error="pollError" :labels="STATE_LABELS">
            <TaskExtras :task="execution" part="outcomes" compact />
          </ProcessBlock>
          <ReplyContent v-if="execution?.partial_text" :text="execution.partial_text" streaming />
          <div v-else-if="chatting && !execution" class="dr-typing"><i /></div>
          <TaskExtras v-if="execution" :task="execution" compact />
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
          :can-attach="!!automaticMode && !busy"
          @send="send"
          @stop="cancelExecution"
          @attach="businessInput?.click()"
          @files="uploadFiles"
          @remove="removeAttachment"
          @options="saveConversationOptions"
        />
        <input ref="businessInput" type="file" accept=".xlsx,.xls,.csv,.tsv,.docx,.pptx,.pdf,.txt,.md,.png,.jpg,.jpeg" multiple hidden @change="uploadBusinessFiles" />
      </footer>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, provide, reactive, ref, toRefs, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { useXiaoju } from '@/composables/useXiaoju'
import Composer from '@/views/xiaoju/Composer.vue'
import ProcessBlock from '@/views/xiaoju/ProcessBlock.vue'
import ThinkingBlock from '@/views/xiaoju/ThinkingBlock.vue'
import TaskExtras from '@/views/xiaoju/TaskExtras.vue'
import ReplyContent from '@/views/xiaoju/ReplyContent.vue'
import XiaojuMark from '@/views/xiaoju/XiaojuMark.vue'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const assistant = useAssistant()

const x = useXiaoju()
provide('xiaoju', reactive(x))
const {
  catalog, loadError, chatting, executing, execution, pollError, uploading, attachments, businessInput,
  automaticMode, STATE_LABELS, busy, input, messages, sessionId, selectedModel, selectedThinking,
  composerBusy, scrollArea, taskCache, fromPage,
} = toRefs(reactive(x))
const {
  loadCatalog, ask, newConversation, saveConversationOptions, cancelExecution, uploadFiles,
  uploadBusinessFiles, dispose, init,
} = x

const composer = ref(null)
const initialized = ref(false)
const drawerWidth = computed(() => (typeof window !== 'undefined' && window.innerWidth < 700 ? '100%' : '620px'))
const visible = computed({
  get: () => assistant.drawerOpen,
  set: (v) => { assistant.drawerOpen = v },
})
const pageTitle = computed(() => route.meta?.title || '工作台')
const firstName = computed(() => auth.profile?.name?.slice(-2) || '你好')
const currentModelName = computed(() => {
  const list = catalog.value.runtime?.model_catalog || []
  const hit = list.find((m) => m.id === selectedModel.value)
  return hit?.name || selectedModel.value || catalog.value.runtime?.model || 'DeepSeek'
})

const contextChips = computed(() => {
  const path = route.path || '/'
  if (path.startsWith('/collections') || path.startsWith('/receivables')) {
    return [
      { label: '回款对比图表', prompt: '查询本月已回款与当月/次月预估回款金额，画一张交互式对比柱状图，并输出未收重点项目 KPI 报表。' },
      { label: '逐笔回款汇报', prompt: '按最新数据生成逐笔回款汇报摘要，突出已逾期未收原因与下一步跟进重点。' },
      { label: '超时未反馈节点', prompt: '查看当前已超时未反馈的回款合同节点，输出整改清单报表。' },
    ]
  }
  if (path.startsWith('/contracts') || path.startsWith('/board') || path.startsWith('/performance')) {
    return [
      { label: '经营总览 + 图表', prompt: '汇总本月新签合同、累计签约与回款完成情况，画一张交互式图表并输出高管 KPI 指标报表。' },
      { label: '商机与招标盘点', prompt: '查询当前商机和招标在建项目进展，汇总关键风险与下一步推进建议。' },
      { label: '项目利润排行', prompt: '查询各项目利润情况，绘制项目利润横向排行图并输出明细报表。' },
    ]
  }
  if (path.startsWith('/operations')) {
    return [
      { label: '我的待办与进度', prompt: '查看我的运营项目、待反馈任务和延期节点，输出按优先级排序的结构化清单报表。' },
      { label: '校园营收趋势图', prompt: '查询运营项目校园实际营收，绘制月度/区域营收对比图表。' },
      { label: '生成项目周报', prompt: '汇总我负责运营项目的本周进展与问题，整理一份清晰的周报草稿。' },
    ]
  }
  if (path.startsWith('/hr')) {
    return [
      { label: '考勤异常汇总', prompt: '查询近期考勤异常与到期预警，输出结构化人事风控报表。' },
      { label: '制度快速问答', prompt: '年休假如何计算？请假与报销分别需要走什么审批流程？' },
    ]
  }
  return [
    { label: '经营数据画图', prompt: '查询本月新签合同和回款情况，画一张交互式对比图表并输出核心 KPI 报表。' },
    { label: '查我的待办', prompt: '查询我当前所有的待办审批、待反馈任务与提醒事项。' },
    { label: '每日支出报表', prompt: '生成今天的每日支出报表，提供下载并汇总大额支出明细。' },
    { label: `洞察「${pageTitle.value}」`, prompt: `结合我当前所在的「${pageTitle.value}」页面，帮我查询核心进展、异常指标与待办事项。` },
  ]
})

function taskFor(m) {
  if (!m.task_id) return null
  if (execution.value?.id === m.task_id) return execution.value
  return taskCache.value[m.task_id] || null
}

const liveTurn = computed(() => (chatting.value || executing.value || execution.value) &&
  !(execution.value && messages.value.some((m) => m.role === 'assistant' && m.task_id === execution.value.id)) &&
  messages.value[messages.value.length - 1]?.role === 'user')

function send() {
  fromPage.value = route.fullPath
  ask()
  nextTick(() => composer.value?.focus())
}
function removeAttachment(id) { attachments.value = attachments.value.filter((f) => f.id !== id) }
function jumpPage(path) { visible.value = false; router.push(path) }
function goFullScreen() {
  const sid = sessionId.value
  const from = route.fullPath
  visible.value = false
  router.push(sid ? { name: 'xiaoju', params: { id: sid }, query: { from } } : { name: 'xiaoju', query: { from } })
}

watch(visible, async (open) => {
  if (!open) return
  fromPage.value = route.fullPath
  if (!initialized.value) {
    initialized.value = true
    await init('')
  } else {
    loadCatalog().catch(() => {})
  }
  if (assistant.drawerPrompt) {
    const q = assistant.drawerPrompt
    assistant.drawerPrompt = ''
    await ask(q)
  }
  nextTick(() => composer.value?.focus())
})

watch(() => route.fullPath, (p) => { fromPage.value = p })
watch(() => [messages.value.length, execution.value?.partial_text, execution.value?.partial_thinking, execution.value?.artifacts?.length], () => {
  nextTick(() => { if (scrollArea.value) scrollArea.value.scrollTop = scrollArea.value.scrollHeight })
})
onBeforeUnmount(() => dispose())
</script>

<style scoped>
.dr-shell { display: flex; flex-direction: column; height: 100%; background: #fff; color: var(--jc-ink); }
.dr-hd {
  display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 13px 16px; border-bottom: 1px solid var(--jc-line-2);
  background: linear-gradient(180deg, #f8f7f3, #ffffff);
}
.dr-brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
.dr-mark {
  display: grid; place-items: center; width: 32px; height: 32px; border-radius: 10px;
  background: linear-gradient(135deg, var(--jc-brand), #2c4fa8); color: #fff; flex-shrink: 0;
  box-shadow: 0 3px 10px rgba(27, 50, 117, .22);
}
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
  margin: auto 0; padding: 24px 18px; border: 1px solid var(--jc-line-2); border-radius: 16px;
  background: linear-gradient(180deg, #faf9f6, #ffffff); text-align: center;
}
.dr-welcome-icon {
  display: inline-grid; place-items: center; width: 46px; height: 46px; border-radius: 14px;
  background: linear-gradient(135deg, var(--jc-brand), #2c4fa8); color: #fff; margin-bottom: 12px;
  box-shadow: 0 8px 20px rgba(27, 50, 117, .2);
}
.dr-welcome h3 { margin: 0 0 8px; font-size: 18px; font-weight: 600; }
.dr-welcome p { margin: 0 auto 14px; max-width: 440px; color: var(--jc-ink-2); font-size: 13.5px; line-height: 1.7; }
.dr-welcome-tags { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; }
.dr-welcome-tags span {
  padding: 3px 10px; border-radius: 999px; background: var(--jc-brand-50);
  color: var(--jc-brand); font-size: 11.5px; font-weight: 500;
}
.dr-turn.user { display: flex; justify-content: flex-end; }
.dr-bubble {
  max-width: 86%; padding: 10px 15px; border-radius: 18px 18px 4px 18px;
  background: var(--jc-brand); color: #fff; font-size: 14.5px; line-height: 1.65;
  white-space: pre-wrap; overflow-wrap: anywhere;
}
.dr-turn.ai { min-width: 0; }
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
</style>
<style>
.xiaoju-copilot-drawer .el-drawer__body { padding: 0 !important; overflow: hidden; }
</style>
