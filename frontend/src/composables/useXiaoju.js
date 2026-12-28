// 小聚对话：会话、任务执行流（SSE + 轮询兜底）、业务确认单、附件、企业微信个人绑定、旧版接入表单。
// 原先写在半屏抽屉 IntegrationAssistant.vue 里，现抽出给独立页面 views/Xiaoju.vue 使用；逻辑与接口保持不变。
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api, { getToken, renewSession } from '@/api/client'
import { useSharedRead } from '@/composables/useSharedRead'
import { useAssistant } from '@/store/assistant'
import { useAuth } from '@/store/auth'
import { canRoster } from '@/views/hr/roster'
import { verifiedConnection } from '@/composables/useWecomAuthorization'
import { isImageFile, taskFiles, useXiaojuFiles } from '@/composables/useXiaojuFiles'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'

export function useXiaoju() {
  const continuation = '请核对我刚确认的业务回执，以我最后修改的内容为准，只继续办理原任务剩余步骤，不重复提交已完成的操作。'
  const assistant = useAssistant()
  const auth = useAuth()
  const router = useRouter()
  const route = useRoute()
  const catalog = ref({ connectors: [], tools_available: 0 })
  const loading = ref(false)
  const loadError = ref(false)
  const restoring = ref(false)
  const chatting = ref(false)
  const working = ref(false)
  const testing = ref(false)
  const saving = ref(false)
  const executing = ref(false)
  const execution = ref(null)
  const focusedActionId = ref('')
  let focusActionTimer
  const pollError = ref(false)
  const manualMode = ref(false)
  const uploading = ref(false)
  const attachments = ref([])
  const businessInput = ref(null)
  const credentialInput = ref(null)
  const importingProvider = ref('')
  const importedCredentials = ref(null)
  const lastInstruction = ref('')
  const automaticMode = computed(() => catalog.value.runtime?.available)
  const rosterOnly = computed(() => !automaticMode.value && canRoster(auth) &&
    !!catalog.value.runtime?.features?.includes('roster_preview'))
  const taskRefresh = new Map()
  const STATE_LABELS = { queued: '正在准备', running: '正在执行', stopping: '正在停止', succeeded: '已完成', partial: '部分完成', awaiting_confirmation: '等待你核对执行单', waiting_input: '等待授权或业务资料', waiting_admin: '等待公司管理员统一授权', failed: '未完成', cancelled: '已停止' }
  const TERMINAL = new Set(['succeeded', 'partial', 'awaiting_confirmation', 'waiting_input', 'waiting_admin', 'failed', 'cancelled'])
  const drafts = new Map()
  const cardDrafts = new Map()
  let pendingSend = null
  let sessionRefresh = 0
  let backgroundTimer
  const sendingExtra = ref(false)
  const cancelling = ref(false)
  let pollTimer
  let pollGeneration = 0
  let initGeneration = 0
  const refreshedResults = new Set()
  function refreshBusiness(results) {
    let changed = false
    for (const result of results || []) {
      if (!result.ok || !result.changed || result.reused || refreshedResults.has(result.result_id)) continue
      refreshedResults.add(result.result_id); changed = true
    }
    if (changed) announceBusinessChange()
  }
  const busy = computed(() => loading.value || restoring.value || chatting.value || working.value || testing.value || saving.value || executing.value || uploading.value)
  const input = ref('')
  const webSearch = ref(false)
  const businessEnabled = ref(false)
  const useMemory = ref(localStorage.getItem('xj_use_memory') !== '0')
  watch(useMemory, (v) => {
    try { localStorage.setItem('xj_use_memory', v ? '1' : '0') } catch { /* ignore */ }
  })
  const selectedPersonaId = ref('')
  const selectedPersona = ref(null)
  const wikiCompileTarget = ref(null)
  function openWikiCompile(payload) {
    wikiCompileTarget.value = payload ? { ...payload, _ts: Date.now() } : null
  }
  const imageThumbs = new Map()
  function rememberThumb(id, file) {
    if (!id || !file || !isImageFile(file)) return ''
    if (imageThumbs.has(id)) return imageThumbs.get(id)
    try {
      const url = URL.createObjectURL(file)
      imageThumbs.set(id, url)
      return url
    } catch { return '' }
  }
  function revokeAllThumbs() {
    for (const url of imageThumbs.values()) {
      try { URL.revokeObjectURL(url) } catch { /* ignore */ }
    }
    imageThumbs.clear()
  }
  const uploads = ref([])
  const messages = ref([])
  const conversations = ref([])
  const sessionId = ref('')
  const taskCache = reactive({})
  const files = useXiaojuFiles({ messages, execution, taskCache, attachments, input, executing,
    canUsePersonal: () => verifiedConnection(catalog.value.wecom_cli),
  })
  const { restricted, readable } = useSharedRead({ messages, sessionId, taskFor:files.taskFor, webSearch, businessEnabled })
  // 只在本次登录的页面内暂存草稿，切换对话时不把附件和引用带到别的业务。
  function rememberDraft() {
    const id = sessionId.value
    if (input.value || webSearch.value || businessEnabled.value || attachments.value.length || files.reference.value) {
      drafts.set(id, { text: input.value, webSearch: webSearch.value, businessEnabled: businessEnabled.value, files: [...attachments.value], ref: files.reference.value, pendingSend })
    } else drafts.delete(id)
  }
  function restoreDraft(id) {
    const draft = drafts.get(id)
    if (!draft) return
    input.value = draft.text
    webSearch.value = !!draft.webSearch
    businessEnabled.value = !!draft.businessEnabled
    attachments.value = draft.files
    files.reference.value = draft.ref
    pendingSend = draft.pendingSend
    drafts.delete(id)
  }
  function detach() {
    streamController?.abort()
    clearTimeout(pollTimer)
    clearTimeout(focusActionTimer)
    pollGeneration++
    executing.value = false
    cancelling.value = false
    assistant.activeTaskId = ''
  }
  function clearTasks() {
    pendingSend = null
    for (const key of Object.keys(taskCache)) delete taskCache[key]
    files.closePreview()
    files.forkFiles.value = []
    files.reference.value = null
    lastInstruction.value = ''
    pollError.value = false
  }
  const selectedModel = ref('')
  const selectedThinking = ref('medium')
  let streamController
  const composerBusy = computed(() => sendingExtra.value || loading.value || restoring.value || chatting.value || working.value || testing.value || saving.value || uploading.value)
  const activeKey = ref('')
  const context = ref([])
  const active = computed(() => catalog.value.connectors.find((c) => c.key === activeKey.value))
  const form = reactive({})
  const result = ref(null)
  const workConfig = ref(null)
  const workToken = ref('')
  const workTest = ref(null)
  const scrollArea = ref(null)
  const localAddress = computed(() => {
    try { return ['localhost', '127.0.0.1', '0.0.0.0', '[::1]'].includes(new URL(catalog.value.public_base_url).hostname) } catch { return false }
  })
  const secretPattern = /jcmcp_[\w-]+|sk-[\w-]{12,}|(?:secret|token|密钥|令牌|api[_ -]?key)\s*[:=：]\s*\S+|[A-Za-z0-9_+/=-]{28,}/i
  function connectedWecom(info) {
    // 授权只更新个人连接状态；当前对话、附件和未发送的输入均保留。
    catalog.value.wecom_cli = { ...info }
    if (!verifiedConnection(info)) files.closePreview()
  }
  function attachWecom(files) {
    if (!files?.length || busy.value) return
    const next = new Map(attachments.value.map(item => [item.id, item]))
    for (const item of files) next.set(item.id, item)
    if (next.size + uploads.value.length > 20) return ElMessage.warning('本轮至多添加 20 份附件。')
    attachments.value = [...next.values()]
    if (rosterOnly.value) businessEnabled.value = true
  }
  async function unbindCli() {
    try {
      await ElMessageBox.confirm('解除后小聚将无法读取你本人的企业微信数据，可随时重新绑定。', '解除企业微信个人连接', { type: 'warning' })
    } catch { return }
    try {
      await api.del('/wecom-personal/binding')
      ElMessage.success('已解除绑定')
      await loadCatalog()
      newConversation()
    } catch { /* 错误已由统一提示处理 */ }
  }


  async function scrollDown() { await nextTick(); if (scrollArea.value) scrollArea.value.scrollTop = scrollArea.value.scrollHeight }
  const connectorName = (key) => catalog.value.connectors.find((c) => c.key === key)?.name || key

  async function loadCatalog() {
    loading.value = true
    loadError.value = false
    try { catalog.value = await api.get('/assistant/catalog', null, { silent: true }) }
    catch { loadError.value = true }
    finally { loading.value = false }
  }
  function selectProvider(key) {
    activeKey.value = key
    importedCredentials.value = null
    result.value = null
    Object.keys(form).forEach((k) => delete form[k])
    active.value?.fields?.forEach((f) => { form[f.key] = f.secret ? '' : f.value })
    scrollDown()
  }
  function openConnector(key) {
    if (busy.value || !catalog.value.connectors.some(connector => connector.key === key)) return
    if (activeKey.value !== key) selectProvider(key)
    manualMode.value = true
    scrollDown()
  }
  async function ask(text = input.value, resume = false, action = 'prompt', workbenchAction = false) {
    const message = text.trim()
    if (!message || composerBusy.value) return
    if (secretPattern.test(message)) {
      input.value = ''
      webSearch.value = false
      businessEnabled.value = false
      messages.value.push({ role: 'assistant', text: '这条内容可能含有密钥，内容未发送。公司密钥请由管理员通过接入文件管理。' })
      scrollDown()
      return
    }
    // 联网只用于手动发送的这份草稿，接入配置和业务操作按钮不继承开关。
    if (restricted.value && (!readable.value || action !== 'prompt' || attachments.value.length || files.reference.value)) {
      return ElMessage.info('请重新核对资料授权，或另开对话处理其他业务。')
    }
    const draft = action === 'prompt' && text === input.value
    const search = !restricted.value && draft && webSearch.value
    const business = restricted.value || workbenchAction || (draft && businessEnabled.value)
    if (rosterOnly.value && !business && (attachments.value.length || /员工|人事|花名册|入职|工号|企微ID/.test(message))) {
      return ElMessage.info('核对员工档案请先开启「公司业务」。')
    }
    const generation = pollGeneration
    const account = auth.profile?.id
    const outOfDate = () => generation !== pollGeneration || account !== auth.profile?.id
    input.value = ''
    if (executing.value && execution.value?.id) {
      sendingExtra.value = true
      try {
        await api.post(`/assistant/tasks/${execution.value.id}/steer`, { message }, { silent: true })
        if (outOfDate()) return
        const extra = { role: 'user', text: message, task_id: execution.value.id }
        const pos = messages.value.findIndex(m => m.role === 'assistant' && m.task_id === execution.value.id)
        if (pos < 0) messages.value.push(extra)
        else messages.value.splice(pos, 0, extra)
        scrollDown()
      } catch (error) {
        if (!outOfDate()) { input.value = message; ElMessage.warning(error.message || '补充要求未发送，请稍后重试') }
      } finally { sendingExtra.value = false }
      return
    }
    const history = messages.value.filter(m => !m.shared_read_only && !files.taskFor(m)?.shared_read_only).slice(-12).map((item) => ({ role: item.role, content: item.text.slice(0, 6000) }))
    const previousId = execution.value?.session_id === sessionId.value || (!execution.value?.session_id && !sessionId.value) ? execution.value?.id : null
    const continuing = resume || /继续|接着|刚才|上面|这个|这张|这些|这项|该项目|该工单|改为|改成|确认|根据上述/.test(message)
    const turn = { role: 'user', text: message, attachments: [...attachments.value] }
    messages.value.push(turn)
    lastInstruction.value = message
    chatting.value = true
    manualMode.value = false
    scrollDown()
    try {
      if (automaticMode.value || restricted.value || (business && /已授权的知识文档\s*#\d+/.test(message)) || (rosterOnly.value && (attachments.value.length || /员工|人事|花名册|入职|工号|企微ID/.test(message)))) {
        const imageIds = attachments.value.filter(isImageFile).map(file => file.id)
        const payload = { message, web_search: search, business_enabled: business, reference: files.reference.value?.request,
          context: business ? context.value : [],
          history: sessionId.value || !business ? [] : history, session_id: sessionId.value || null, model: selectedModel.value || null,
          thinking: selectedThinking.value, action, attachment_ids: attachments.value.map(file => file.id),
          images: imageIds, use_memory: useMemory.value, persona_id: selectedPersonaId.value || null,
          current_page: business ? (fromPage.value || route.path).slice(0, 250) : '', resume_task_id: continuing && business ? previousId : null }
        const key = JSON.stringify(payload)
        if (pendingSend?.key !== key) {
          pendingSend = { key, id: [...crypto.getRandomValues(new Uint8Array(16))].map(n => n.toString(16).padStart(2, '0')).join('') }
        }
        const task = await api.post('/assistant/tasks', { ...payload, request_id: pendingSend.id }, { silent: true, timeout: 80000 })
        if (outOfDate()) return
        pendingSend = null
        webSearch.value = false
        businessEnabled.value = restricted.value || !!task.shared_read_only
        uploads.value = []
        const submitted = messages.value[messages.value.length - 1]
        submitted.task_id = task.id
        if (task.personnel || task.roster_plan) {
          submitted.text = attachments.value.length ? `核对员工档案（${attachments.value.length} 份附件）` : '核对员工档案（文字录入）'
          submitted.attachments = []
          lastInstruction.value = ''
        }
        attachments.value = []
        files.reference.value = null
        trackTask(task)
        return
      }
      const r = await api.post('/assistant/chat', {
        message, context: business ? context.value : [], business_enabled: business, web_search: search,
      }, { silent: true })
      if (outOfDate()) return
      webSearch.value = false
      businessEnabled.value = false
      messages.value.push({ role: 'assistant', text: r.message, links: r.links, providers: r.providers })
      if (r.providers?.length) { context.value = r.providers; selectProvider(r.providers[0]) }
      else { activeKey.value = ''; Object.keys(form).forEach((k) => delete form[k]) }
    } catch (error) {
      if (outOfDate()) return
      messages.value.pop()
      input.value = message
      ElMessage.warning(error.message || '本次未能发送，请稍后重试。')
    }
    finally { chatting.value = false; scrollDown() }
  }
  function trackTask(task) {
    if (execution.value?.id && execution.value.id !== task.id) taskCache[execution.value.id] = execution.value
    execution.value = task
    sessionId.value = task.session_id
    assistant.activeTaskId = task.id
    executing.value = true
    clearTimeout(pollTimer)
    pollGeneration++
    if (TERMINAL.has(task.state)) applyTask(task, pollGeneration)
    else {
      refreshConversations().catch(() => {})
      streamExecution(task.id, pollGeneration)
    }
  }
  async function applyTask(task, generation) {
    if (generation !== pollGeneration) return true
    execution.value = task
    refreshBusiness(task.business_results)
    pollError.value = false
    if (!TERMINAL.has(task.state)) return false
    executing.value = false
    cancelling.value = false
    assistant.activeTaskId = ''
    const providers = [...new Set((task.outcomes || []).map((r) => r.provider))]
    if (providers.length) { context.value = providers; selectProvider(providers[0]) }
    if (!messages.value.some((m) => m.role === 'assistant' && m.task_id === task.id)) messages.value.push({ role: 'assistant', text: task.message, links: task.links, task_id: task.id, shared_read_only: task.shared_read_only })
    refreshConversations().catch(() => {})
    if (providers.length) await loadCatalog()
    return true
  }
  function applyDelta(delta, generation) {
    if (generation !== pollGeneration || !execution.value) return
    if (delta.id && execution.value.id !== delta.id) return
    if (typeof delta.partial_text === 'string') execution.value.partial_text = delta.partial_text
    if (typeof delta.partial_thinking === 'string') execution.value.partial_thinking = delta.partial_thinking
    pollError.value = false
  }
  async function streamExecution(id, generation, retry = 0) {
    streamController?.abort()
    const controller = new AbortController()
    streamController = controller
    let watchdog
    const fallbackOrReconnect = () => {
      if (generation !== pollGeneration || !executing.value) return
      if (retry < 3) {
        const delay = 800 * (2 ** retry)
        pollTimer = setTimeout(() => {
          if (generation === pollGeneration && executing.value) streamExecution(id, generation, retry + 1)
        }, delay)
      } else {
        pollError.value = true
        pollExecution(id, generation)
      }
    }
    function heartbeat() {
      clearTimeout(watchdog)
      watchdog = setTimeout(() => {
        if (generation !== pollGeneration || !executing.value) return
        controller.abort()
        fallbackOrReconnect()
      }, 22000)
    }
    heartbeat()
    try {
      const token = getToken()
      const response = await fetch(`/api/v1/assistant/tasks/${id}/stream`, { headers: { Authorization: `Bearer ${token}` }, signal: controller.signal })
      if (!response.ok || !response.body) throw new Error('stream unavailable')
      if (generation !== pollGeneration) return
      pollError.value = false
      const renewed = response.headers.get('x-refresh-token')
      renewSession(token, renewed)
      const reader = response.body.getReader(), decoder = new TextDecoder()
      let buffer = ''
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        heartbeat()
        buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n')
        let boundary
        while ((boundary = buffer.indexOf('\n\n')) >= 0) {
          const block = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2)
          const lines = block.split('\n')
          const eventLine = lines.find((line) => line.startsWith('event: '))
          const eventName = eventLine ? eventLine.slice(7).trim() : 'task'
          const data = lines.find((line) => line.startsWith('data: '))
          if (!data) continue
          if (eventName === 'error') throw new Error('session unavailable')
          const parsed = JSON.parse(data.slice(6))
          if (eventName === 'delta') {
            applyDelta(parsed, generation)
            continue
          }
          if (await applyTask(parsed, generation)) { await reader.cancel(); return }
        }
      }
      if (generation === pollGeneration && executing.value) fallbackOrReconnect()
    } catch (error) {
      if (!controller.signal.aborted && generation === pollGeneration && executing.value) {
        if (error?.message === 'session unavailable') {
          pollError.value = true
          pollExecution(id, generation)
        } else {
          fallbackOrReconnect()
        }
      }
    } finally { clearTimeout(watchdog) }
  }
  async function pollExecution(id, generation) {
    if (generation !== pollGeneration) return
    try {
      const task = await api.get(`/assistant/tasks/${id}`, null, { silent: true, timeout: 15000 })
      if (generation !== pollGeneration) return
      if (await applyTask(task, generation)) return
      pollTimer = setTimeout(() => pollExecution(id, generation), 700)
    } catch (error) {
      if (generation !== pollGeneration) return
      if ([40101, 40102, 40301, 40401].includes(error.code)) {
        detach(); clearTasks(); clearSensitive()
        drafts.delete(sessionId.value)
        messages.value = []; execution.value = null; sessionId.value = ''
        refreshConversations().catch(() => {})
        ElMessage.warning('当前对话已不可访问，请新建对话。')
        return
      }
      pollError.value = true
      pollTimer = setTimeout(() => pollExecution(id, generation), 2500)
    }
  }
  // 任务单独改为指定可见时，账号角色、菜单和项目成员可能都没变。
  watch(() => auth.profile, (current, prior) => {
    if (!current || current.id !== prior?.id || current.permission_revision !== prior.permission_revision) return
    if (!automaticMode.value || restoring.value || !sessionId.value && !conversations.value.length) return
    refreshConversations(true).catch(() => {})
  })
  async function refreshConversations(checkActive = false) {
    const account = auth.profile?.id
    const run = ++sessionRefresh
    clearTimeout(backgroundTimer)
    const id = checkActive && /^[a-f0-9]{32}$/.test(sessionId.value) ? sessionId.value : ''
    try {
      const values = await api.get('/assistant/sessions', id ? { active: id } : null, { silent: true })
      if (run === sessionRefresh && account === auth.profile?.id) conversations.value = values
    } catch (error) {
      if (!id || run !== sessionRefresh || account !== auth.profile?.id || id !== sessionId.value ||
          ![40301, 40401].includes(error.code)) throw error
      dispose()
      input.value = ''
      attachments.value = []
      context.value = []
      assistant.draftTransfer = null
      if (route.name === 'xiaoju' && route.params.id === id) router.replace({ name: 'xiaoju' })
      ElMessage.warning(error.message || '当前对话已不可用，请新建对话')
      refreshConversations().catch(() => {})
    } finally {
      if (run === sessionRefresh && conversations.value.some(c => c.active_task_id && c.id !== sessionId.value)) {
        backgroundTimer = setTimeout(() => refreshConversations().catch(() => {}), 7000)
      }
    }
  }
  function newConversation() {
    if (composerBusy.value) return
    if (sessionId.value) rememberDraft()
    detach()
    clearTasks()
    clearSensitive()
    sessionId.value = ''; execution.value = null; messages.value = []; context.value = []
    restoreDraft('')
    refreshConversations().catch(() => {})
    selectedModel.value = catalog.value.runtime?.model || ''
    selectedThinking.value = catalog.value.runtime?.thinking || 'medium'
  }
  async function loadConversation(id) {
    if (!id) { newConversation(); return }
    rememberDraft()
    detach()
    const generation = pollGeneration
    clearTasks()
    clearSensitive()
    restoring.value = true
    executing.value = false
    execution.value = null
    messages.value = []
    try {
      const conversation = await api.get('/assistant/sessions/' + id, null, { silent: true })
      if (generation !== pollGeneration) return
      sessionId.value = conversation.id; messages.value = conversation.messages || []
      files.forkFiles.value = taskFiles({ session_id: id, workspace_files: conversation.workspace_files })
      restoreDraft(id)
      selectedModel.value = conversation.model; selectedThinking.value = conversation.thinking
      context.value = []
      lastInstruction.value = messages.value.findLast(m => m.role === 'user')?.text || ''
      if (conversation.last_task_id) {
        const task = await api.get('/assistant/tasks/' + conversation.last_task_id, null, { silent: true })
        if (generation !== pollGeneration) return
        execution.value = task
        if (!TERMINAL.has(task.state)) {
          executing.value = true
          assistant.activeTaskId = task.id
          streamExecution(task.id, generation)
        } else if (!messages.value.some(m => m.role === 'assistant' && m.task_id === task.id)) {
          messages.value.push({ role: 'assistant', text: task.message, task_id: task.id, links: task.links, shared_read_only: task.shared_read_only })
        }
      }
      const ids = messages.value.filter(m => m.role === 'assistant' && m.task_id && m.task_id !== conversation.last_task_id)
        .map(m => m.task_id).reverse()
      const pending = Object.keys(conversation.pending || {}).filter(key => ids.includes(key))
      restoreRecent([...new Set([...pending, ...ids.slice(0, 5)])], generation)
      refreshConversations().catch(() => {})
      scrollDown()
    } catch (error) {
      if (generation !== pollGeneration) return
      sessionId.value = ''; messages.value = []
      ElMessage.warning(error.message || '无法恢复对话，请新建对话')
    } finally {
      if (generation === pollGeneration) restoring.value = false
    }
  }
  async function restoreRecent(ids, generation) {
    // 最近几轮按次序恢复，避免长会话同时发起大量历史请求。
    for (const taskId of ids) {
      if (generation !== pollGeneration) return
      await loadTask(taskId, true)
    }
  }
  async function forkConversation() {
    try {
      const result = await api.post(`/assistant/sessions/${sessionId.value}/fork`, {}, { silent: true })
      await refreshConversations(); await loadConversation(result.id)
    } catch (error) { ElMessage.warning(error.message || '无法复制对话') }
  }
  async function saveConversationOptions() {
    if (!sessionId.value) return
    try { await api.patch(`/assistant/sessions/${sessionId.value}`, { model: selectedModel.value, thinking: selectedThinking.value }, { silent: true }) }
    catch (error) { ElMessage.warning(error.message || '设置未保存') }
  }
  async function downloadWorkspace(file, fileSessionId) {
    const id = fileSessionId || sessionId.value || execution.value?.session_id
    if (id) await api.download(`/assistant/sessions/${id}/files`, { path: file.path }, file.path.split('/').pop())
  }
  async function showTask(id) {
    try { execution.value = await api.get(`/assistant/tasks/${id}`, null, { silent: true }); scrollDown() }
    catch (error) { ElMessage.warning(error.message || '无法读取执行记录') }
  }
  async function cancelExecution() {
    if (!executing.value || !execution.value?.id || cancelling.value) return
    cancelling.value = true
    const generation = pollGeneration
    try {
      const task = await api.post('/assistant/tasks/' + execution.value.id + '/cancel', {})
      if (generation !== pollGeneration || !executing.value) return
      if (TERMINAL.has(task.state)) {
        streamController?.abort()
        clearTimeout(pollTimer)
        await applyTask(task, ++pollGeneration)
      } else execution.value = task
    } catch { if (generation === pollGeneration) cancelling.value = false }
  }
  async function uploadFiles(files) {
    files = Array.from(files || [])
    if (busy.value || !files.length || !(automaticMode.value || rosterOnly.value)) return
    if (rosterOnly.value && files.some(file => !/\.(xlsx|csv)$/i.test(file.name))) {
      return ElMessage.warning('本地员工档案仅支持 XLSX 或 CSV 文件。')
    }
    if (files.length + attachments.value.length + uploads.value.filter(item => !files.includes(item.file)).length > 20) { ElMessage.warning('一次最多上传 20 个文件'); return }
    const generation = pollGeneration
    const owner = auth.profile?.id, epoch = auth.sessionEpoch, revision = auth.profile?.permission_revision
    const valid = () => generation === pollGeneration && auth.profile?.id === owner &&
      auth.sessionEpoch === epoch && auth.profile?.permission_revision === revision
    const selected = files.map(file => ({ file, state: '等待上传' }))
    uploads.value = [...uploads.value.filter(item => !files.includes(item.file)), ...selected]
    uploading.value = true
    try {
      for (const item of uploads.value.filter(item => item.state === '等待上传')) {
        if (!valid()) return
        item.state = '上传中'
        try {
          if (item.file.size > 50 * 1024 ** 2 || !item.file.size) throw new Error('文件为空或超过 50 MB')
          const uploaded = await api.upload('/assistant/business/files', item.file, {}, { silent: true })
          if (!valid()) return
          if (isImageFile(item.file) || isImageFile(uploaded)) {
            const previewUrl = rememberThumb(uploaded.id, item.file)
            uploaded.is_image = true
            if (previewUrl) uploaded.preview_url = previewUrl
          }
          attachments.value.push(uploaded)
          uploads.value = uploads.value.filter(entry => entry !== item)
        } catch (error) {
          if (!valid()) return
          item.state = '上传失败'
          item.error = error.message || '上传失败'
        }
      }
    } finally { uploading.value = false }
  }
  async function uploadBusinessFiles(event) {
    const files = Array.from(event.target.files || [])
    event.target.value = ''
    await uploadFiles(files)
  }
  function updateTask(updated) {
    if (updated.session_id !== sessionId.value) return
    if (updated.id === execution.value?.id) execution.value = updated
    else taskCache[updated.id] = updated
    const message = messages.value.find(m => m.role === 'assistant' && m.task_id === updated.id)
    if (message) message.text = updated.message
    refreshConversations().catch(() => {})
  }
  async function handleDecision(decision, approved, id = execution.value?.id) {
    if (decision?.result) refreshBusiness([{ ...decision.result, reused: decision.reused }])
    if (!id) return
    const generation = (taskRefresh.get(id) || 0) + 1
    taskRefresh.set(id, generation)
    const current = id === execution.value?.id ? execution.value : taskCache[id]
    if (decision?.action) cardDrafts.delete(decision.action.id)
    if (decision?.action && current) {
      current.business_actions = current.business_actions.map(a => a.id === decision.action.id ? decision.action : a)
    }
    try {
      const updated = await api.get('/assistant/tasks/' + id, null, { silent: true })
      if (updated.session_id !== sessionId.value || generation !== taskRefresh.get(id)) return
      updateTask(updated)
    } catch { ElMessage.warning('暂时无法刷新回执，请重新打开小聚查看') }
    if (decision?.continuation_error) ElMessage.warning('上一步已完成，后续任务未启动。' + decision.continuation_error)
    const next = decision?.next_task
    if (approved && next && next.session_id === sessionId.value && id === execution.value?.id && !executing.value) {
      messages.value.push({ role: 'user', text: continuation, task_id: next.id })
      trackTask(next)
    }
    if (!decision?.edited && (id === execution.value?.id || next?.id === execution.value?.id)) scrollDown()
  }
  function openAuthorization(url) {
    if (['https://work.weixin.qq.com/', 'https://www.ningmengyun.com/'].includes(url)) window.open(url, '_blank', 'noopener,noreferrer')
  }
  function chooseCredentialFile(provider) {
    importingProvider.value = provider
    credentialInput.value?.click()
  }
  async function downloadPersonalConfig(url) {
    if (/^\/assistant\/workbuddy-config\/[a-f0-9]{32}$/.test(url)) await api.download(url, null, 'mcp.json')
  }
  async function importCredentialFile(event) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file || busy.value) return
    if (file.size > 65536) { ElMessage.warning('请使用不超过 64KB 的接入文件'); return }
    const provider = importingProvider.value
    openConnector(provider)
    const generation = initGeneration
    const account = auth.profile?.id
    saving.value = true
    try {
      const imported = await api.upload('/assistant/credentials/import', file, { provider })
      if (generation !== initGeneration || account !== auth.profile?.id || activeKey.value !== provider) return
      importedCredentials.value = imported
      result.value = null
      for (const key of imported.fields) form[key] = ''
    } catch { /* 接口已经提示导入失败。 */ }
    finally { saving.value = false; scrollDown() }
  }
  function clearSensitive() {
    Object.keys(form).forEach((k) => delete form[k])
    workConfig.value = null
    workToken.value = ''
    workTest.value = null
    importedCredentials.value = null
    result.value = null
    activeKey.value = ''
    webSearch.value = false
    businessEnabled.value = false
    uploads.value = []
    input.value = ''
    attachments.value = []
  }
  function navigate(path) { assistant.closeDrawer(); router.push(path) }
  async function copy(text) {
    try { await navigator.clipboard.writeText(text); ElMessage.success('已复制') }
    catch { ElMessage.warning('浏览器无法复制，请手动选择内容或下载配置文件') }
  }
  function downloadConfig() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(workConfig.value, null, 2)], { type: 'application/json' }))
    const a = document.createElement('a'); a.href = url; a.download = 'mcp.json'; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 2000)
  }
  async function prepareWorkbuddy() {
    if (busy.value) return
    if (!workToken.value && active.value?.has_token) {
      try { await ElMessageBox.confirm('当前已有个人令牌。生成新配置会重置令牌，原有 WorkBuddy 连接需要更新配置。', '生成新的连接配置', { confirmButtonText: '重置并生成', cancelButtonText: '取消', type: 'warning' }) }
      catch { return }
    }
    working.value = true
    workTest.value = null
    try {
      if (!workToken.value) workToken.value = (await api.post('/auth/mcp-token/reset')).token
      workConfig.value = { mcpServers: { [catalog.value.server_name]: { type: 'streamableHttp', url: `${catalog.value.public_base_url.replace(/\/$/, '')}/mcp`, headers: { Authorization: `Bearer ${workToken.value}` } } } }
      workTest.value = await api.post('/mcp-config/test', { token: workToken.value }, { silent: true })
    } catch (error) { workTest.value = { ok: false, message: error.message || '检测失败，请重试' } }
    finally { working.value = false; await loadCatalog(); scrollDown() }
  }
  function generateCallback() {
    const tokenBytes = crypto.getRandomValues(new Uint8Array(16))
    form.wecom_callback_token = Array.from(tokenBytes, (v) => v.toString(16).padStart(2, '0')).join('')
    form.wecom_callback_aes_key = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32)))).replace(/=+$/, '')
    result.value = null
  }
  function copyCallback() { copy(`URL: ${catalog.value.callback_url}\nToken: ${form.wecom_callback_token}\nEncodingAESKey: ${form.wecom_callback_aes_key}`) }
  async function configure(persist) {
    if (busy.value || !active.value?.can_configure) return
    const selected = active.value.key
    const imported = importedCredentials.value?.provider === selected ? importedCredentials.value : null
    const callbacks = ['wecom_callback_token', 'wecom_callback_aes_key']
    const missing = active.value.fields.filter(f => !form[f.key]?.trim() && !f.configured &&
      !imported?.fields.includes(f.key) && !callbacks.includes(f.key))
    if (missing.length) { ElMessage.warning('请补充：' + missing.map((f) => f.label).join('、')); return }
    if (persist) saving.value = true
    else testing.value = true
    result.value = null
    try {
      const values = Object.fromEntries(Object.entries(form).filter(([, value]) => value?.trim()))
      const response = await api.post(`/assistant/connectors/${selected}/configure`, {
        values, save: persist, import_id: imported?.import_id,
      }, { silent: true })
      result.value = response
      if (response.saved) {
        importedCredentials.value = null
        active.value.fields.forEach((f) => { if (['wecom_secret', 'lemoncloud_app_secret'].includes(f.key)) form[f.key] = '' })
        await loadCatalog()
      }
    } catch (error) { result.value = { ok: false, message: error.message || '连接检测失败，请稍后重试' } }
    finally { testing.value = false; saving.value = false; scrollDown() }
  }

  // ---------------- 独立页面：初始化、路由同步、清理 ----------------
  const fromPage = ref('')  // 从哪个业务页面打开小聚，作为任务上下文
  async function focusConfirmationFromQuery(targetSessionId, generation) {
    const actionId = typeof route.query.action === 'string' ? route.query.action.trim() : ''
    if (!actionId || !targetSessionId) return
    const exp = typeof route.query.exp === 'string' ? Number(route.query.exp) : 0
    const sig = typeof route.query.sig === 'string' ? route.query.sig.trim() : ''
    let targetTaskId = ''
    if (exp && sig) {
      try {
        const check = await api.get('/assistant/confirm-link/verify', {
          session_id: targetSessionId,
          action_id: actionId,
          exp,
          sig,
        }, { silent: true })
        if (generation !== initGeneration) return
        if (!check?.valid) {
          ElMessage.warning(check?.reason || '确认卡链接已过期或无效，请在当前对话中核对最新确认单。')
        } else if (check.task_id) {
          targetTaskId = check.task_id
        }
      } catch { /* 网络抖动时仍允许本账号在对话内手动核对 */ }
    }
    if (targetTaskId && targetTaskId !== execution.value?.id && !taskCache[targetTaskId]) {
      await loadTask(targetTaskId, true)
      if (generation !== initGeneration) return
    }
    focusedActionId.value = actionId
    clearTimeout(focusActionTimer)
    focusActionTimer = setTimeout(() => { focusedActionId.value = '' }, 8000)
    await nextTick()
    const cardEl = document.querySelector(`[data-action-id="${CSS.escape ? CSS.escape(actionId) : actionId.replace(/"/g, '')}"]`)
    if (cardEl && typeof cardEl.scrollIntoView === 'function') {
      cardEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
    if (route.query.action || route.query.exp || route.query.sig) {
      const cleaned = { ...route.query }
      delete cleaned.action
      delete cleaned.exp
      delete cleaned.sig
      router.replace({ query: cleaned }).catch(() => {})
    }
  }
  async function init(routeSessionId, drawer = false) {
    const current = ++initGeneration
    const obsolete = () => current !== initGeneration || !auth.canUseXiaoju
    fromPage.value = drawer ? route.fullPath : typeof route.query.from === 'string' ? route.query.from.slice(0, 250) : ''
    await Promise.all([
      loadCatalog(),
      refreshConversations().catch(() => {}),
    ])
    if (obsolete()) return
    if (automaticMode.value || rosterOnly.value || routeSessionId) {
      try {
        // 新建对话跳转时，路由守卫可能先刷新权限，导致本页在新地址生效前挂载。
        const activeId = drawer ? '' : String(route.params.id || '')
        if (activeId) {
          await loadConversation(activeId)
          if (obsolete()) return
          await focusConfirmationFromQuery(activeId, current)
        } else {
          selectedModel.value = catalog.value.runtime?.model || ''; selectedThinking.value = catalog.value.runtime?.thinking || 'medium'
          // 仅在无历史会话时兼容检查遗留无 session 任务，避免每次开新对话全盘扫描 tasks 目录。
          if (!conversations.value.length) {
            const tasks = await api.get('/assistant/tasks', null, { silent: true })
            if (obsolete()) return
            const pending = tasks.find((task) => !task.session_id && (!TERMINAL.has(task.state) || task.state === 'awaiting_confirmation'))
            if (pending) {
              execution.value = pending
              messages.value = [{ role: 'assistant', text: pending.message, task_id: pending.id }]
              if (!TERMINAL.has(pending.state)) { executing.value = true; pollGeneration++; streamExecution(pending.id, pollGeneration) }
            }
          }
        }
      } catch { /* 状态恢复失败不阻止用户发起新任务 */ }
    }
    if (drawer || obsolete()) return
    if (route.params.id && route.params.id !== sessionId.value && route.params.id !== routeSessionId) {
      await loadConversation(String(route.params.id))
      if (obsolete()) return
      await focusConfirmationFromQuery(String(route.params.id), current)
    }
    if (assistant.draftTransfer) {
      const draft = assistant.draftTransfer
      assistant.draftTransfer = null
      if (draft.account === auth.profile?.id && draft.sessionId === sessionId.value) {
        input.value = draft.text
        webSearch.value = !!draft.webSearch
        businessEnabled.value = !!draft.businessEnabled
        attachments.value = draft.attachments
        files.reference.value = draft.reference
        selectedModel.value = draft.model
        selectedThinking.value = draft.thinking
        if (draft.personaId) selectedPersonaId.value = draft.personaId
      }
    }
    if (assistant.initialDraft) {
      businessEnabled.value = true
      input.value = assistant.initialDraft
      assistant.initialDraft = ''
      return
    }
    const queryPrompt = typeof route.query.q === 'string'
      ? route.query.q
      : (typeof route.query.prompt === 'string' ? route.query.prompt : '')
    const workbenchAction = !!assistant.initialMessage || typeof route.query.prompt === 'string'
    const initial = assistant.initialMessage || queryPrompt
    if (initial && !loadError.value) {
      assistant.initialMessage = ''
      if (typeof route.query.q === 'string' || typeof route.query.prompt === 'string') {
        const query = { ...route.query }
        delete query.q
        delete query.prompt
        await router.replace({ query })
        if (obsolete()) return
      }
      await ask(initial, false, 'prompt', workbenchAction)
    }
  }
  function dispose() {
    uploads.value = []
    revokeAllThumbs()
    wikiCompileTarget.value = null
    initGeneration++
    detach()
    sessionRefresh++
    clearTimeout(backgroundTimer)
    drafts.clear()
    taskRefresh.clear()
    cardDrafts.clear()
    clearSensitive()
    clearTasks()
    conversations.value = []; messages.value = []; execution.value = null; sessionId.value = ''
    executing.value = false; restoring.value = false
  }
  async function loadTask(id, quiet = false) {
    if (!id || taskCache[id]) return
    const generation = pollGeneration
    try {
      const task = await api.get('/assistant/tasks/' + id, null, { silent: true })
      if (generation === pollGeneration && task.session_id === sessionId.value) taskCache[id] = task
    } catch (error) { if (!quiet) ElMessage.warning(error.message || '无法读取执行记录') }
  }
  return {
    ...files,
    restricted, readable,
    continuation,
    cardDrafts,
    restoring,
    catalog,
    loading,
    loadError,
    chatting,
    working,
    testing,
    saving,
    executing,
    execution,
    focusedActionId,
    pollError,
    manualMode,
    uploading,
    attachments,
    businessInput,
    credentialInput,
    importingProvider,
    importedCredentials,
    lastInstruction,
    automaticMode,
    rosterOnly,
    STATE_LABELS,
    TERMINAL,
    busy,
    input,
    webSearch,
    businessEnabled,
    useMemory,
    selectedPersonaId,
    selectedPersona,
    wikiCompileTarget,
    openWikiCompile,
    uploads,
    messages,
    conversations,
    sessionId,
    selectedModel,
    selectedThinking,
    composerBusy,
    cancelling,
    activeKey,
    context,
    active,
    form,
    result,
    workConfig,
    workToken,
    workTest,
    scrollArea,
    localAddress,
    secretPattern,
    connectedWecom,
    attachWecom,
    unbindCli,
    scrollDown,
    connectorName,
    loadCatalog,
    selectProvider,
    openConnector,
    ask,
    applyTask,
    streamExecution,
    pollExecution,
    refreshConversations,
    newConversation,
    loadConversation,
    forkConversation,
    saveConversationOptions,
    downloadWorkspace,
    showTask,
    cancelExecution,
    uploadFiles,
    uploadBusinessFiles,
    updateTask,
    handleDecision,
    openAuthorization,
    chooseCredentialFile,
    downloadPersonalConfig,
    importCredentialFile,
    clearSensitive,
    navigate,
    copy,
    downloadConfig,
    prepareWorkbuddy,
    generateCallback,
    copyCallback,
    configure,
    fromPage,
    init,
    dispose,
    taskCache,
    loadTask,
  }
}
