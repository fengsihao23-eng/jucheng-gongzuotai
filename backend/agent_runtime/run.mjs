// Full Pi manages sessions. Native tools run in a separate credential-free container.
import { mkdirSync, existsSync, chmodSync, renameSync, realpathSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { lazyStream } from '@earendil-works/pi-ai'
import { createAgentSession, SessionManager, SettingsManager, DefaultResourceLoader, ModelRuntime,
  createCodingTools, createGrepTool, createFindTool, createLsTool,
  createCodemodeExtension, createToolSearchExtension, createMcpExtension } from '@earendil-works/pi-coding-agent'

process.umask(0o077)
const runtimeDir = dirname(fileURLToPath(import.meta.url))
const send = value => process.stdout.write(JSON.stringify(value) + '\n')
const pending = new Map()
let buffer = '', started = false, session, sequence = 0, credential = '', heartbeatTimer = null

const DEFAULT_READ_ONLY_TOOLS = new Set([
  'list_business_capabilities',
  'describe_business_operation',
  'read_document_text',
  'read_web_source',
  'read_business_action',
  'read_business_result',
  'find_page',
  'inspect_environment',
])

// 任何写入、确认、工作区、配置或文件产出类工具均不允许并发。
const NEVER_PARALLEL_TOOLS = new Set([
  'workspace_tool',
  'prepare_task_feedback',
  'install_workbuddy',
  'prepare_personal_workbuddy',
  'connect_enterprise',
  'run_cli',
  'create_office_document',
  'create_proposal',
  'analyze_spreadsheets',
  'render_chart_artifact',
  'render_table_artifact',
  'read',
  'write',
  'edit',
  'bash',
  'grep',
  'find',
  'ls',
])

function redactText(raw) {
  let text = String(raw || '')
  if (credential && credential.length >= 4) text = text.split(credential).join('[redacted]')
  return text.replace(/(?:sk-|jcmcp_)[A-Za-z0-9_-]+/g, '[redacted]')
}

function classifyError(error, lastMessage = null) {
  const rawMessage = String(lastMessage?.errorMessage || error?.message || error || '')
  const text = redactText(rawMessage).slice(0, 400)
  const lower = text.toLowerCase()
  const statusMatch = text.match(/\b(401|403|404|408|429|500|502|503|504|520|522|524)\b/)
  const httpStatus = Number(error?.status || error?.statusCode || lastMessage?.statusCode || (statusMatch ? statusMatch[1] : 0)) || null

  if (/session access changed/i.test(text)) {
    return { code: 'scope_changed', httpStatus: 403, retryable: false, detail: text }
  }
  if (error?.name === 'AbortError' || lastMessage?.stopReason === 'aborted' || /\babort(?:ed)?\b/i.test(lower)) {
    return { code: 'aborted', httpStatus, retryable: false, detail: text }
  }
  if (httpStatus === 429 || /rate[_\s-]?limit|too many requests|quota|throttl/i.test(lower)) {
    return { code: 'rate_limited', httpStatus: httpStatus || 429, retryable: true, detail: text }
  }
  if (httpStatus === 408 || httpStatus === 504 || /timeout|timed out|etimedout|headers timeout|gateway timeout/i.test(lower)) {
    return { code: 'gateway_timeout', httpStatus: httpStatus || 504, retryable: true, detail: text }
  }
  if ((httpStatus && httpStatus >= 500) || /bad gateway|service unavailable|internal server error|overloaded|upstream/i.test(lower)) {
    return { code: 'upstream_5xx', httpStatus: httpStatus || 502, retryable: true, detail: text }
  }
  if (/econnrefused|econnreset|enotfound|fetch failed|socket hang up|network/i.test(lower)) {
    return { code: 'network_error', httpStatus, retryable: true, detail: text }
  }
  if (httpStatus === 404 || /model[_\s-]?not[_\s-]?found|does not exist|unsupported model|invalid model/i.test(lower)) {
    return { code: 'model_unavailable', httpStatus: httpStatus || 404, retryable: true, detail: text }
  }
  if (httpStatus === 401 || /unauthorized|invalid[_\s-]?api[_\s-]?key|authentication/i.test(lower)) {
    return { code: 'auth_error', httpStatus: 401, retryable: false, detail: text }
  }
  if (/context[_\s-]?length|maximum context|too many tokens|token limit/i.test(lower)) {
    return { code: 'context_overflow', httpStatus: httpStatus || 400, retryable: false, detail: text }
  }
  if (lastMessage?.stopReason === 'error' || /agent failed/i.test(lower)) {
    return { code: 'model_error', httpStatus, retryable: true, detail: text }
  }
  return { code: 'runtime_error', httpStatus, retryable: false, detail: text }
}

// 读写协调栅栏：只读查询可并发，写入/确认严格独占串行，且保持原始调用顺序不插队。
class ToolCoordinator {
  constructor(maxParallel = 4) {
    this.maxParallel = Math.max(1, Math.min(8, Number(maxParallel) || 4))
    this.activeReads = 0
    this.activeWrite = false
    this.queue = []
    this.maxConcurrentReads = 0
    this.parallelCalls = 0
    this.sequentialCalls = 0
    this.blockedCalls = 0
    this.totalDurationMs = 0
  }

  activeCount() {
    return this.activeReads + (this.activeWrite ? 1 : 0)
  }

  _drain() {
    while (this.queue.length > 0) {
      const head = this.queue[0]
      if (head.kind === 'read') {
        if (this.activeWrite || this.activeReads >= this.maxParallel) break
        this.queue.shift()
        this.activeReads++
        if (this.activeReads > this.maxConcurrentReads) this.maxConcurrentReads = this.activeReads
        head.resolve()
      } else {
        if (this.activeWrite || this.activeReads > 0) break
        this.queue.shift()
        this.activeWrite = true
        head.resolve()
        break
      }
    }
  }

  acquire(kind) {
    const releaseRead = () => {
      this.activeReads = Math.max(0, this.activeReads - 1)
      this._drain()
    }
    const releaseWrite = () => {
      this.activeWrite = false
      this._drain()
    }
    if (kind === 'read' && this.queue.length === 0 && !this.activeWrite && this.activeReads < this.maxParallel) {
      this.activeReads++
      if (this.activeReads > this.maxConcurrentReads) this.maxConcurrentReads = this.activeReads
      return Promise.resolve(releaseRead)
    }
    if (kind === 'write' && this.queue.length === 0 && !this.activeWrite && this.activeReads === 0) {
      this.activeWrite = true
      return Promise.resolve(releaseWrite)
    }
    return new Promise(resolve => {
      this.queue.push({
        kind,
        resolve: () => resolve(kind === 'read' ? releaseRead : releaseWrite),
      })
    })
  }

  snapshot() {
    return {
      parallelCalls: this.parallelCalls,
      sequentialCalls: this.sequentialCalls,
      blockedCalls: this.blockedCalls,
      maxConcurrentReads: this.maxConcurrentReads,
      totalDurationMs: this.totalDurationMs,
    }
  }
}

process.stdin.setEncoding('utf8')
process.stdin.on('data', chunk => {
  buffer += chunk
  for (;;) {
    const index = buffer.indexOf('\n')
    if (index < 0) break
    const line = buffer.slice(0, index); buffer = buffer.slice(index + 1)
    if (!line) continue
    try {
      const frame = JSON.parse(line)
      if (!started) { started = true; run(frame).catch(fail) }
      else if (frame.type === 'tool_result') { pending.get(frame.id)?.(frame.result); pending.delete(frame.id) }
      else if (frame.type === 'cancel') session?.abort()
      else if (frame.type === 'steer') session?.steer(frame.message)
    } catch (error) { fail(error) }
  }
})
process.stdin.on('end', () => {
  if (heartbeatTimer) clearInterval(heartbeatTimer)
  session?.dispose()
  process.exit(0)
})

function fail(error, lastMessage = null) {
  if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null }
  if (process.env.XIAOJU_RUNTIME_DEBUG === '1') {
    console.error(redactText(error?.stack || error))
  }
  const classified = classifyError(error, lastMessage)
  send({
    type: 'error',
    message: '小聚本次执行未完成，请查看已保存步骤后继续。',
    errorCode: classified.code,
    httpStatus: classified.httpStatus,
    retryable: classified.retryable,
    detail: classified.detail,
  })
  session?.dispose()
  process.exit(1)
}

function callHost(name, args, meta = null) {
  const id = String(++sequence)
  const payload = meta ? { type: 'tool_call', id, name, args, ...meta } : { type: 'tool_call', id, name, args }
  return new Promise(resolve => { pending.set(id, resolve); send(payload) })
}

async function run(init) {
  credential = init.apiKey || ''
  mkdirSync(init.sessionDir, { recursive: true, mode: 0o700 })
  const agentDir = join(init.sessionDir, 'config')
  const contextDir = join(init.sessionDir, 'context')
  const sessionFile = join(init.sessionDir, 'session.jsonl')
  mkdirSync(agentDir, { recursive: true, mode: 0o700 })
  mkdirSync(contextDir, { recursive: true, mode: 0o700 })

  if (init.action === 'fork') {
    const manager = SessionManager.forkFrom(init.sourceFile, contextDir, init.sessionDir)
    renameSync(manager.getSessionFile(), sessionFile)
    send({ type: 'done', message: '已复制对话上下文。' })
    process.exit(0)
  }

  const modelRuntime = await ModelRuntime.create({ authPath: join(agentDir, 'auth.json'), modelsPath: null, allowModelNetwork: false })
  const rawBaseUrl = String(init.baseUrl || '')
  const protocol = String(init.protocol || 'auto').toLowerCase()
  const useAnthropic = protocol === 'anthropic'
    || (protocol !== 'openai' && (/\/messages\/?$/i.test(rawBaseUrl) || /ai\.ctaigw\.cn/i.test(rawBaseUrl)))
  const providerId = useAnthropic ? 'anthropic' : 'deepseek'
  const cleanBaseUrl = useAnthropic
    ? rawBaseUrl.replace(/\/v1\/messages\/?$/i, '').replace(/\/v1\/?$/i, '').replace(/\/chat\/completions\/?$/i, '')
    : rawBaseUrl.replace(/\/chat\/completions\/?$/i, '')
  modelRuntime.registerProvider(providerId, { baseUrl: cleanBaseUrl, apiKey: init.apiKey })
  const template = useAnthropic
    ? (modelRuntime.getModel('anthropic', init.model) || modelRuntime.getModel('anthropic', 'claude-sonnet-4-5') || modelRuntime.getModel('anthropic', 'claude-haiku-4-5'))
    : (modelRuntime.getModel('deepseek', init.model) || modelRuntime.getModel('deepseek', 'deepseek-flash'))
  const modelMeta = init.modelMeta && typeof init.modelMeta === 'object' ? init.modelMeta : {}
  const contextWindow = Number(modelMeta.contextWindow) || Number(template?.contextWindow) || 128000
  const supportsReasoning = typeof modelMeta.reasoning === 'boolean' ? modelMeta.reasoning : true
  const model = {
    ...template,
    id: init.model,
    name: init.model,
    provider: providerId,
    baseUrl: cleanBaseUrl,
    ...(useAnthropic ? {
      api: 'anthropic-messages',
      reasoning: supportsReasoning,
      contextWindow,
      maxTokens: init.maxOutputTokens || 8192,
    } : {}),
  }

  const cacheRetention = ['none', 'short', 'long'].includes(String(init.cacheRetention || ''))
    ? String(init.cacheRetention)
    : 'short'
  const maxToolOutputChars = Math.max(4000, Math.min(200000, Number(init.maxToolOutputChars) || 24000))

  function capToolText(text) {
    const str = String(text ?? '')
    if (str.length <= maxToolOutputChars) return str
    const headLen = Math.floor(maxToolOutputChars * 0.85)
    const tailLen = Math.max(400, maxToolOutputChars - headLen - 200)
    const omitted = str.length - headLen - tailLen
    return `${str.slice(0, headLen)}\n\n[内容过长，中间已省略 ${omitted} 字符以保护上下文预算；如需完整数据请使用分页参数或缩小筛选条件]\n\n${str.slice(-tailLen)}`
  }

  const stream = modelRuntime.streamSimple.bind(modelRuntime)
  modelRuntime.streamSimple = (m, context, options) => lazyStream(m, async () => {
    const scope = await callHost('check_session_scope', {})
    if (!scope?.ok) throw new Error('Session access changed')
    return stream(m, context, {
      ...options,
      maxTokens: init.maxOutputTokens || 8192,
      maxRetries: 1,
      ...(useAnthropic ? { cacheRetention } : {}),
    })
  })

  const intake = init.profile === 'intake'
  const parallelEnabled = !intake && init.toolExecution !== 'sequential'
  const readOnlyToolSet = new Set(Array.isArray(init.readOnlyTools) ? init.readOnlyTools : DEFAULT_READ_ONLY_TOOLS)
  for (const forbidden of NEVER_PARALLEL_TOOLS) readOnlyToolSet.delete(forbidden)
  const hasStaticOpList = Array.isArray(init.readOnlyOperations)
  const readOnlyOpSet = new Set(hasStaticOpList ? init.readOnlyOperations : [])
  const supportsEffectProbe = init.supportsEffectProbe === true
  const probedEffectCache = new Map()
  const coordinator = new ToolCoordinator(init.maxParallelTools || 4)

  let waitingForConfirmation = false, turns = 0, budgetExceeded = false
  let orderFence = Promise.resolve()
  let emptyDiscoveryStreak = 0
  let lastDiscoverySig = ''

  async function resolveBusinessReadOnly(args) {
    const opId = typeof args?.operation_id === 'string' ? args.operation_id : ''
    if (!opId) return false
    if (opId === 'mcp.proj.milestone_update') {
      const action = args?.request?.body?.action ?? 'query'
      return action === 'query'
    }
    if (hasStaticOpList && readOnlyOpSet.has(opId)) return true
    if (supportsEffectProbe) {
      if (probedEffectCache.has(opId)) return probedEffectCache.get(opId) === 'query'
      try {
        const probe = await callHost('check_operation_effect', { operation_id: opId, request: args?.request || {} })
        const effect = probe?.effect || (probe?.read_only === true ? 'query' : 'confirm')
        if (probe?.ok && effect) probedEffectCache.set(opId, effect)
        return probe?.ok === true && effect === 'query'
      } catch {
        return false
      }
    }
    return false
  }

  function blockedConfirmationResult() {
    coordinator.blockedCalls++
    return {
      content: [{ type: 'text', text: JSON.stringify({ ok: false, blocked: true, requires_confirmation: true, message: '请等待本人确认具体执行单。' }) }],
      details: {},
      terminate: true,
    }
  }

  function isStaticReadOnlyTool(name) {
    return readOnlyToolSet.has(name) && !NEVER_PARALLEL_TOOLS.has(name)
  }

  const tools = init.tools.map(spec => {
    const staticReadOnly = isStaticReadOnlyTool(spec.name)
    const dynamicBusiness = spec.name === 'execute_business_operation' && parallelEnabled && (hasStaticOpList || supportsEffectProbe)
    const executionMode = (parallelEnabled && (staticReadOnly || dynamicBusiness)) ? 'parallel' : 'sequential'

    return {
      ...spec,
      label: spec.description.split('。')[0],
      executionMode,
      execute: async (_id, args) => {
        if (waitingForConfirmation) return blockedConfirmationResult()

        const opId = spec.name === 'execute_business_operation' && typeof args?.operation_id === 'string' ? args.operation_id : ''
        let isReadOnly = staticReadOnly
        let releasePromise

        if (spec.name === 'execute_business_operation') {
          if (opId && opId !== 'mcp.proj.milestone_update' && hasStaticOpList && readOnlyOpSet.has(opId)) {
            isReadOnly = true
            releasePromise = coordinator.acquire('read')
          } else if (opId === 'mcp.proj.milestone_update' && (args?.request?.body?.action ?? 'query') === 'query' && (hasStaticOpList || supportsEffectProbe)) {
            isReadOnly = true
            releasePromise = coordinator.acquire('read')
          } else if (supportsEffectProbe && opId) {
            // 保持原始调用顺序做宿主预查后再排队，防止读写交错乱序。
            const ticket = orderFence.then(async () => {
              const ro = await resolveBusinessReadOnly(args)
              return { ro, release: coordinator.acquire(ro ? 'read' : 'write') }
            })
            orderFence = ticket.then(() => {}, () => {})
            const resolved = await ticket
            isReadOnly = resolved.ro
            releasePromise = resolved.release
          } else {
            isReadOnly = false
            releasePromise = coordinator.acquire('write')
          }
        } else {
          releasePromise = coordinator.acquire(isReadOnly ? 'read' : 'write')
        }

        const release = await releasePromise
        const startedAt = Date.now()
        try {
          if (waitingForConfirmation) {
            send({ type: 'tool_timing', tool: spec.name, operationId: opId || undefined, mode: isReadOnly ? 'parallel' : 'sequential', durationMs: 0, ok: false, blocked: true })
            return blockedConfirmationResult()
          }
          if (isReadOnly) coordinator.parallelCalls++
          else coordinator.sequentialCalls++

          const meta = isReadOnly ? { readOnly: true } : { readOnly: false }
          const result = await callHost(spec.name, args, meta)
          const durationMs = Math.max(1, Date.now() - startedAt)
          coordinator.totalDurationMs += durationMs
          const ok = result?.ok !== false && result?.isError !== true
          send({ type: 'tool_timing', tool: spec.name, operationId: opId || undefined, mode: isReadOnly ? 'parallel' : 'sequential', durationMs, ok })

          if (intake && Array.isArray(result?._active_tools)) {
            session.setActiveToolsByName(result._active_tools.filter(name => init.tools.some(tool => tool.name === name)))
            delete result._active_tools
          }
          if (spec.name === 'list_business_capabilities' && result && typeof result === 'object') {
            const ops = Array.isArray(result.operations) ? result.operations : []
            const sig = ops.map(o => o?.operation_id || '').join(',')
            if (result.matched === false || ops.length === 0 || (sig && sig === lastDiscoverySig)) {
              emptyDiscoveryStreak++
            } else {
              emptyDiscoveryStreak = 0
            }
            lastDiscoverySig = sig
            if (emptyDiscoveryStreak >= 3) {
              result.discovery_warning = '已连续多次目录检索无新命中。请停止重复搜索，基于已查到的可用模块直接执行或如实向用户说明当前缺少该业务入口。'
            }
          } else if (spec.name === 'execute_business_operation') {
            emptyDiscoveryStreak = 0
          }
          if (result?.requires_confirmation) waitingForConfirmation = true
          return {
            content: [{ type: 'text', text: capToolText(JSON.stringify(result)) }],
            details: {},
            terminate: result?.requires_confirmation === true,
          }
        } finally {
          release()
        }
      },
    }
  })

  if (init.workspaceEnabled) {
    for (const spec of [...createCodingTools('/workspace'), createGrepTool('/workspace'), createFindTool('/workspace'), createLsTool('/workspace')]) {
      tools.push({
        ...spec,
        executionMode: 'sequential',
        execute: async (id, args) => {
          if (waitingForConfirmation) return blockedConfirmationResult()
          // The SDK advertises trusted skill paths; allow read-only access to these resources.
          if (spec.name === 'read') {
            try {
              if (realpathSync(args.path).startsWith(realpathSync(join(runtimeDir, 'resources')) + '/')) {
                return spec.execute(id, args)
              }
            } catch { /* regular workspace read */ }
          }
          const release = await coordinator.acquire('write')
          const startedAt = Date.now()
          try {
            if (waitingForConfirmation) return blockedConfirmationResult()
            coordinator.sequentialCalls++
            const result = await callHost('workspace_tool', { tool: spec.name, args }, { readOnly: false })
            const durationMs = Math.max(1, Date.now() - startedAt)
            coordinator.totalDurationMs += durationMs
            send({ type: 'tool_timing', tool: 'workspace_tool', operationId: spec.name, mode: 'sequential', durationMs, ok: !result?.isError })
            if (result && Array.isArray(result.content)) {
              return {
                ...result,
                content: result.content.map(block => (
                  block && block.type === 'text' && typeof block.text === 'string'
                    ? { ...block, text: capToolText(block.text) }
                    : block
                )),
              }
            }
            return result
          } finally {
            release()
          }
        },
      })
    }
  }

  const policy = pi => {
    pi.on('tool_call', () => waitingForConfirmation ? { block: true, reason: '请等待本人确认具体执行单。', terminate: true } : undefined)
  }

  const settingsManager = SettingsManager.inMemory({
    defaultTools: ['+codemode', '+tool_search'],
    compaction: { enabled: true, reserveTokens: 16384, keepRecentTokens: 20000 },
    retry: { enabled: true, maxRetries: 1, baseDelayMs: 1000 },
    cacheWarming: { enabled: false },
  })
  // Resource directories are trusted application resources, never the script workspace.
  const resourceLoader = new DefaultResourceLoader({
    cwd: contextDir,
    agentDir,
    settingsManager,
    noContextFiles: true,
    noSkills: true,
    noPromptTemplates: true,
    noThemes: true,
    noExtensions: true,
    additionalSkillPaths: intake ? [] : [join(runtimeDir, 'resources/skills')],
    additionalPromptTemplatePaths: intake ? [] : [join(runtimeDir, 'resources/prompts')],
    additionalExtensionPaths: [join(runtimeDir, 'resources/extensions/company-policy.mjs')],
    systemPrompt: init.system + '\n工作文件位于独立环境 /workspace；read、write、edit、bash 等工具只操作此环境。用户明确要求实际运行、重新读取或核验文件时，必须在本次调用工具执行，不能只沿用历史结果。网络与公司业务请调用已授权业务工具。',
    extensionFactories: intake ? [policy] : [policy, createCodemodeExtension({ mode: 'on' }), createToolSearchExtension(), createMcpExtension()],
  })
  await resourceLoader.reload()
  if (resourceLoader.getExtensions().errors.length) throw new Error('Extension loading failed')

  const manager = SessionManager.open(sessionFile, init.sessionDir, contextDir)
  if (!existsSync(sessionFile) && init.history?.length) {
    for (const message of init.history) {
      manager.appendMessage(message.role === 'user'
        ? { role: 'user', content: message.content, timestamp: Date.now() }
        : { role: 'assistant', content: [{ type: 'text', text: message.content }], api: model.api, provider: model.provider, model: model.id, stopReason: 'stop', timestamp: Date.now(), usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } })
    }
  }

  ;({ session } = await createAgentSession({
    cwd: contextDir,
    agentDir,
    modelRuntime,
    model,
    thinkingLevel: init.thinking || 'medium',
    noTools: 'builtin',
    tools: intake ? tools.map(t => t.name) : [...tools.map(t => t.name), 'codemode', 'tool_search', 'mcp__*'],
    customTools: tools,
    resourceLoader,
    sessionManager: manager,
    settingsManager,
  }))
  session.agent.toolExecution = parallelEnabled ? 'parallel' : 'sequential'

  const finishTurn = session.agent.finishTurn
  session.agent.finishTurn = async (turn, signal) => {
    turns++
    if (waitingForConfirmation || turns >= (init.maxTurns || 80)) {
      budgetExceeded = !waitingForConfirmation
      return { action: 'end' }
    }
    return finishTurn?.(turn, signal)
  }

  let inputTokens = 0, outputTokens = 0, cacheReadTokens = 0, cacheWriteTokens = 0, totalTokens = 0
  session.subscribe(event => {
    if (event.type === 'message_update' && event.assistantMessageEvent?.type === 'text_delta' && event.assistantMessageEvent.delta) {
      send({ type: 'text_delta', delta: event.assistantMessageEvent.delta })
    }
    if (event.type === 'message_update' && event.assistantMessageEvent?.type === 'thinking_delta' && event.assistantMessageEvent.delta) {
      send({ type: 'thinking_delta', delta: event.assistantMessageEvent.delta })
    }
    if (event.type === 'turn_end' && event.message?.usage) {
      const u = event.message.usage
      const inp = Number(u.input || u.inputTokens || 0)
      const out = Number(u.output || u.outputTokens || 0)
      const cr = Number(u.cacheRead || u.cacheReadTokens || 0)
      const cw = Number(u.cacheWrite || u.cacheWriteTokens || 0)
      const tot = Number(u.totalTokens || (inp + out + cr + cw))
      inputTokens += inp
      outputTokens += out
      cacheReadTokens += cr
      cacheWriteTokens += cw
      totalTokens += tot
    }
    if (['auto_compaction_start', 'auto_compaction_end', 'auto_retry_start', 'auto_retry_end'].includes(event.type)) {
      send({ type: 'runtime_event', event: event.type })
    }
  })

  await session.bindExtensions({})

  const heartbeatMs = init.heartbeatMs === undefined ? 15000 : Number(init.heartbeatMs)
  if (Number.isFinite(heartbeatMs) && heartbeatMs > 0) {
    heartbeatTimer = setInterval(() => {
      send({ type: 'heartbeat', ts: Date.now(), turns, activeTools: coordinator.activeCount() })
    }, Math.max(1000, heartbeatMs))
    heartbeatTimer.unref?.()
  }

  send({
    type: 'ready',
    engine: 'pi-coding-agent',
    version: '1.3.0',
    toolExecution: session.agent.toolExecution,
    skills: resourceLoader.getSkills().skills.map(s => ({ name: s.name, description: s.description })),
    tools: session.getActiveToolNames(),
    thinking: session.thinkingLevel,
  })

  const buildUsage = () => ({
    inputTokens,
    outputTokens,
    cacheReadTokens,
    cacheWriteTokens,
    totalTokens: totalTokens || (inputTokens + outputTokens + cacheReadTokens + cacheWriteTokens),
  })

  if (init.action === 'compact') {
    let message = '已压缩对话上下文，保留摘要和近期执行记录。'
    try {
      await session.compact()
    } catch (error) {
      if (/nothing to compact|not enough messages|already compacted/i.test(error.message)) {
        message = '当前上下文较短，暂不需要整理。'
      } else {
        throw error
      }
    }
    if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null }
    send({ type: 'done', message, turns, usage: buildUsage(), toolMetrics: coordinator.snapshot() })
  } else {
    await session.prompt(init.message)
    const last = [...session.messages].reverse().find(m => m.role === 'assistant')
    if (!last || ['error', 'aborted'].includes(last.stopReason)) {
      return fail(new Error(last?.errorMessage || 'Agent failed'), last)
    }
    if (heartbeatTimer) { clearInterval(heartbeatTimer); heartbeatTimer = null }
    send({
      type: 'done',
      message: session.getLastAssistantText() || (waitingForConfirmation ? '执行单已准备好，等待你确认。' : '执行结束。'),
      turns,
      budgetExceeded,
      usage: buildUsage(),
      toolMetrics: coordinator.snapshot(),
    })
  }
  if (existsSync(sessionFile)) chmodSync(sessionFile, 0o600)
  session.dispose()
  process.exit(0)
}
