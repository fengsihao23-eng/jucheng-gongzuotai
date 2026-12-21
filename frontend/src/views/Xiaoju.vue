<!-- 小聚全屏旗舰工作台：三栏布局（历史会话 + 旗舰阅读/富媒体交互流 + 可选交付工件与文件墙），保留严谨的权限边界与人工确认单。 -->
<template>
  <div class="xj" :class="{ 'side-open': sideOpen, 'side-collapsed': sideCollapsed, 'inspector-open': showInspector }">
    <aside class="side" aria-label="小聚对话列表">
      <div class="side-hd">
        <button type="button" class="brand" title="返回工作台" @click="router.push(backTo)">
          <span class="mark"><XiaojuMark /></span><b>小聚</b>
          <span class="brand-tag">智脑</span>
        </button>
        <button type="button" class="icon" title="收起侧栏" aria-label="收起侧栏" @click="toggleSide">
          <svg viewBox="0 0 20 20" width="18" height="18"><rect x="3" y="4" width="14" height="12" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.4" /><path d="M8 4v12" stroke="currentColor" stroke-width="1.4" /></svg>
        </button>
      </div>
      <button type="button" class="new" :disabled="busy" @click="startNew">
        <svg viewBox="0 0 20 20" width="16" height="16"><path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" /></svg>
        新对话<kbd>{{ isMac ? '⌘' : 'Ctrl' }} K</kbd>
      </button>
      <div class="search">
        <svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><circle cx="9" cy="9" r="5" fill="none" stroke="currentColor" stroke-width="1.5" /><path d="M13 13l3.5 3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>
        <input v-model="keyword" placeholder="搜索对话" aria-label="搜索对话" />
      </div>
      <nav class="list">
        <template v-for="g in groups" :key="g.label">
          <div class="gl">{{ g.label }}</div>
          <div v-for="c in g.items" :key="c.id" v-record-delete="conversationRemoval(c)" class="conv" :class="{ on: c.id === sessionId }">
            <button type="button" class="ct" :disabled="busy && c.id !== sessionId" @click="openConv(c.id)">
              <i v-if="c.active_task_id" class="live" title="正在执行" />{{ c.title || '新对话' }}
            </button>
            <el-dropdown trigger="click" @command="(cmd) => onConvCmd(c, cmd)">
              <button type="button" class="more" aria-label="对话操作" @click.stop>⋯</button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="fork" :disabled="busy">复制为新对话</el-dropdown-item>
                  <el-dropdown-item command="compact" :disabled="busy || c.id !== sessionId || messages.length < 2">整理上下文</el-dropdown-item>
                  <el-dropdown-item command="remove" divided :disabled="busy || !!c.active_task_id">删除</el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </div>
        </template>
        <p v-if="!groups.length" class="none">{{ keyword ? '没有匹配的对话' : '还没有对话' }}</p>
      </nav>
      <div class="side-ft">
        <div v-if="catalog.wecom_cli?.available" class="cli on">
          <i class="ok" />企业微信个人连接 · {{ catalog.wecom_cli.operations }} 项
          <button type="button" class="link" @click="unbindCli">解除</button>
        </div>
        <button v-else-if="catalog.wecom_cli" type="button" class="cli" :disabled="bindingLoading" @click="startBind">
          <i />绑定我的企业微信<span>读取本人待办、日程、文档</span>
        </button>
        <button type="button" class="back" aria-label="关闭小聚" @click="router.push(backTo)">
          <svg viewBox="0 0 20 20" width="14" height="14"><path d="M11.5 5.5L7 10l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
          返回工作台
        </button>
      </div>
    </aside>
    <div class="scrim" @click="sideOpen = false" />

    <main class="main">
      <header class="top">
        <button type="button" class="icon menu" aria-label="对话列表" @click="openSide">
          <svg viewBox="0 0 20 20" width="18" height="18"><rect x="3" y="4" width="14" height="12" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.4" /><path d="M8 4v12" stroke="currentColor" stroke-width="1.4" /></svg>
        </button>
        <span class="title">{{ currentTitle }}</span>
        <span v-if="catalog.runtime?.available" class="model-pill" :title="`${currentModelMeta.name}（${currentModelMeta.vendor || '已启用'}）`">
          <i :class="{ err: pingState && !pingState.reachable }" />
          <span>{{ currentModelMeta.name }}</span>
          <small v-if="pingState?.reachable" class="jc-num">{{ pingState.latency_ms }}ms</small>
        </span>
        <span v-if="catalog.runtime?.available" class="ready" title="执行引擎已就绪 · 写操作需本人确认"><i />按你的账号权限办事</span>
        <el-button v-if="automaticMode" size="small" plain :loading="pinging" class="ping-btn" @click="pingModel">探活</el-button>
        <el-button v-if="automaticMode" size="small" plain :disabled="composerBusy" @click="businessMenu = true">能办什么</el-button>
        <button
          v-if="sessionArtifacts.length || sessionFiles.length"
          type="button"
          class="icon inspector-btn"
          :class="{ active: showInspector }"
          :title="showInspector ? '收起交付工件与文件墙' : '展开交付工件与文件墙'"
          @click="showInspector = !showInspector"
        >
          <svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.45"><rect x="3" y="4" width="14" height="12" rx="2.5" /><path d="M12.5 4v12" /></svg>
          <span class="insp-count jc-num">{{ sessionArtifacts.length + sessionFiles.length }}</span>
        </button>
        <button v-if="messages.length" type="button" class="icon" title="新对话" aria-label="新对话" :disabled="busy" @click="startNew">
          <svg viewBox="0 0 20 20" width="17" height="17"><path d="M11.5 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h8a1.5 1.5 0 0 0 1.5-1.5V8.5M9 11l6.5-6.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>
        </button>
      </header>

      <div class="stage">
        <div class="stage-center">
          <div ref="scrollArea" class="scroll" @scroll="onScroll">
            <div class="col">
              <div v-if="loadError" class="load-err"><p>暂时无法连接小聚。</p><el-button @click="loadCatalog">重新加载</el-button></div>

              <!-- 空对话：旗舰欢迎台 + 场景推荐 -->
              <section v-else-if="!messages.length && !chatting && !execution" class="hero">
                <div class="hero-mark"><XiaojuMark :size="30" /></div>
                <div class="hero-pills">
                  <span>{{ (catalog.runtime?.model_catalog || catalog.runtime?.models || []).length || 1 }} 款旗舰模型</span>
                  <span>交互式 ECharts 图表</span>
                  <span>实时语音输入</span>
                  <span>执行单人工确认</span>
                </div>
                <h1>{{ greeting }}，{{ firstName }}</h1>
                <p>查经营、画图表、出报表、办业务。支持打字或语音口述，按你的真实权限办事，重要操作先请你核对确认单。</p>
                <Composer ref="composer" v-model="input" v-model:selected-model="selectedModel" v-model:thinking="selectedThinking" hero
                  :attachments="attachments" :models="catalog.runtime?.models || []" :model-catalog="catalog.runtime?.model_catalog || []"
                  :disabled="composerBusy" :executing="executing" :uploading="uploading" :can-attach="!!automaticMode && !busy"
                  @send="send" @stop="cancelExecution" @attach="businessInput?.click()"
                  @files="uploadFiles" @remove="removeAttachment" @options="saveConversationOptions" />
                <div class="cards">
                  <button v-for="s in SUGGESTIONS" :key="s.text" type="button" class="card" :disabled="busy" @click="ask(s.text)">
                    <span class="ci" v-html="s.icon" />
                    <div class="card-hd"><b>{{ s.title }}</b><em v-if="s.tag">{{ s.tag }}</em></div>
                    <span class="card-txt">{{ s.text }}</span>
                  </button>
                </div>
                <div class="conn">
                  <button v-for="c in catalog.connectors" :key="c.key" type="button" class="cn connector-tile" :class="{ ok: c.state === 'connected' || c.state === 'ready' }" :disabled="busy" @click="ask(`帮我接入 ${c.name}`)">
                    <i />{{ c.name }}<span>{{ c.state_label }}</span>
                  </button>
                </div>
                <p v-if="catalog.wecom_cli?.requires_password_change" class="notice">企业微信个人授权已保存。请先在个人中心更换演示密码，再使用真实数据。<a @click="navigate('/account')">去修改密码</a></p>
              </section>

              <!-- 消息流 -->
              <template v-for="(m, i) in messages" :key="i">
                <div v-if="m.role === 'user'" class="turn user"><div class="bubble">{{ m.text }}</div></div>
                <article v-else class="turn ai" aria-label="小聚的回复">
                  <div class="ai-body">
                    <ThinkingBlock v-if="taskFor(m)?.thinking" :thinking="taskFor(m).thinking" :active="false" />
                    <ProcessBlock v-if="taskFor(m)" :task="taskFor(m)" :live="false" :labels="STATE_LABELS">
                      <TaskExtras :task="taskFor(m)" part="outcomes" />
                    </ProcessBlock>
                    <ReplyContent :text="m.text" />
                    <TaskExtras v-if="taskFor(m)" :task="taskFor(m)" />
                    <div v-if="m.links?.length" class="links message-links"><button v-for="l in m.links" :key="l.path" type="button" @click="navigate(l.path)">{{ l.label }} →</button></div>
                    <div v-if="m.providers?.length > 1" class="links"><button v-for="k in m.providers" :key="k" type="button" :disabled="busy" @click="selectProvider(k)">{{ connectorName(k) }}</button></div>
                    <div class="acts" aria-label="回复操作">
                      <button type="button" :title="copiedReply === i ? '已复制' : '复制回复'" :aria-label="copiedReply === i ? '已复制回复' : '复制回复'" @click="copyReply(m.text, i)">
                        <svg v-if="copiedReply === i" viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><path d="M4.5 10l3.5 3.5 7.5-8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" /></svg>
                        <svg v-else viewBox="0 0 20 20" width="16" height="16" aria-hidden="true"><rect x="7" y="7" width="9" height="10" rx="2" fill="none" stroke="currentColor" stroke-width="1.4" /><path d="M12 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2" fill="none" stroke="currentColor" stroke-width="1.4" /></svg>
                      </button>
                      <button type="button" title="导出 Markdown 文档" aria-label="导出 Markdown 文档" @click="exportReport(m.text, 'md')">
                        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3.5h7l3 3v10H5z M12 3.5v3h3 M7.5 11.5h5M7.5 14h3.5" /></svg>
                      </button>
                      <button type="button" title="导出可打印 HTML 汇报稿" aria-label="导出可打印 HTML 汇报稿" @click="exportReport(m.text, 'html')">
                        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5v9M6.5 9l3.5 3.5L13.5 9M4 14.5v2h12v-2" /></svg>
                      </button>
                      <button v-if="m.task_id && !taskFor(m)" type="button" title="查看工作过程" aria-label="查看工作过程" @click="loadTask(m.task_id)">
                        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><circle cx="10" cy="10" r="6.5" /><path d="M10 6.5V10l2.5 1.5" stroke-linecap="round" /></svg>
                      </button>
                      <button v-if="i === messages.length - 1 && lastInstruction && !busy && execution && ['failed', 'cancelled'].includes(execution.state)" type="button" title="重试" aria-label="重试" @click="ask(lastInstruction)">
                        <svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true"><path d="M15.5 8A6 6 0 1 0 16 12M15.5 3.5V8H11" stroke-linecap="round" stroke-linejoin="round" /></svg>
                      </button>
                      <span v-if="taskFor(m)?.metrics?.model" class="act-metrics jc-num">
                        {{ shortModelName(taskFor(m).metrics.model) }}
                        <template v-if="taskFor(m).metrics.latency_ms"> · {{ (taskFor(m).metrics.latency_ms / 1000).toFixed(1) }}s</template>
                        <template v-if="taskFor(m).metrics.tool_count"> · {{ taskFor(m).metrics.tool_count }} 步工具</template>
                        <template v-if="taskFor(m).metrics.output_tokens"> · {{ taskFor(m).metrics.output_tokens }} tokens</template>
                      </span>
                    </div>
                  </div>
                </article>
              </template>

              <!-- 正在进行的一轮 -->
              <article v-if="liveTurn" class="turn ai" aria-label="小聚正在回复" :aria-busy="true">
                <div class="ai-body">
                  <ThinkingBlock
                    v-if="execution?.partial_thinking"
                    :thinking="execution.partial_thinking"
                    :active="executing && !execution?.partial_text"
                  />
                  <ProcessBlock v-if="execution" :task="execution" :live="executing" :poll-error="pollError" :labels="STATE_LABELS">
                    <TaskExtras :task="execution" part="outcomes" />
                  </ProcessBlock>
                  <ReplyContent v-if="execution?.partial_text" :text="execution.partial_text" streaming />
                  <div v-else-if="chatting && !execution" class="typing" role="status" aria-label="正在思考"><i /></div>
                  <TaskExtras v-if="execution" :task="execution" />
                </div>
              </article>
              <span class="sr-only" role="status">{{ executing || chatting ? '小聚正在回复' : messages.length ? '小聚回复已完成' : '' }}</span>

              <section v-if="active && (!automaticMode || manualMode)" class="setup-card" :aria-label="`${active.name}接入配置`">
                <div class="setup-heading"><div><span class="section-label">接入操作</span><h3>{{ active.name }}</h3></div><a :href="active.docs" target="_blank" rel="noopener noreferrer">官方说明 ↗</a></div>
                <p class="setup-summary">{{ active.summary }}</p>

                <template v-if="active.key === 'workbuddy'">
                  <ol class="setup-steps"><li>生成个人配置，权限与你的工作台账号一致。</li><li>自动检查服务握手与工具发现。</li><li>在 WorkBuddy「插件 → MCP 服务器 → 配置 MCP」中合并配置，保存后查看连接状态。</li></ol>
                  <div class="scope-note">可调用 {{ catalog.tools_available }} 个已授权工具。生成配置后的客户端导入，需要在 WorkBuddy 完成。</div>
                  <el-button type="primary" :loading="working" :disabled="busy && !working" @click="prepareWorkbuddy">{{ workConfig ? '重新检测服务连接' : '生成并检测连接配置' }}</el-button>
                  <div v-if="workConfig" class="workbuddy-output">
                    <div class="output-heading"><b>个人 MCP 配置</b><span>仅在本次面板中显示</span></div>
                    <pre>{{ JSON.stringify(workConfig, null, 2) }}</pre>
                    <div class="setup-actions"><el-button size="small" @click="copy(JSON.stringify(workConfig, null, 2))">复制配置</el-button><el-button size="small" @click="downloadConfig">下载 mcp.json</el-button></div>
                    <p class="jc-muted jc-small">配置含个人令牌。请合并到现有 mcpServers 中；关闭面板后会清除本次显示的配置。</p>
                  </div>
                  <div v-if="workTest" class="connection-result" :class="workTest.ok ? 'success' : 'failure'" role="status">
                    <b>{{ workTest.ok ? `服务自检通过 · 发现 ${workTest.tools?.length || 0} 个工具` : '服务自检未通过' }}</b>
                    <p>{{ workTest.ok ? '下一步：将配置导入 WorkBuddy，客户端中的连接状态仍待确认。' : workTest.message }}</p>
                  </div>
                </template>

                <template v-else>
                  <div v-if="!active.can_configure" class="scope-note">你可以查看说明。企业级凭证配置与连接检测，请由平台管理员登录后完成。</div>
                  <template v-else>
                    <div v-if="active.key === 'lemoncloud'" class="scope-note">当前支持验证柠檬云财税开放平台的应用基础授权。账套授权及现有财务同步接口还需联调，验证保存后保留演示模式。</div>
                    <div v-else class="callback-info"><span class="section-label">接收消息回调地址</span><code>{{ catalog.callback_url }}</code><el-button size="small" @click="copy(catalog.callback_url)">复制地址</el-button><p v-if="localAddress" class="jc-small jc-muted">当前使用本机地址。正式回调前，需要将服务器 PUBLIC_BASE_URL 配置为企业微信可访问的 HTTPS 域名。</p></div>
                    <el-form label-position="top" :disabled="busy" @submit.prevent>
                      <el-form-item v-for="field in active.fields" :key="field.key" :label="field.label" :for="`assistant-${field.key}`">
                        <el-input :id="`assistant-${field.key}`" v-model="form[field.key]" :aria-label="field.label" :type="field.secret ? 'password' : 'text'" :show-password="field.secret" :maxlength="512" :placeholder="field.configured ? '已配置，留空沿用' : field.hint" autocomplete="off" />
                        <div class="field-hint">{{ field.hint }}<span v-if="field.configured"> · 服务器已配置</span></div>
                      </el-form-item>
                    </el-form>
                    <div v-if="active.key === 'wecom'" class="callback-actions"><el-button size="small" :disabled="busy" @click="generateCallback">生成新的回调密钥</el-button><el-button v-if="form.wecom_callback_token && form.wecom_callback_aes_key" size="small" @click="copyCallback">复制回调配置</el-button><p class="jc-small jc-muted">回调 Token 和 EncodingAESKey 需与企业微信后台保持一致。</p></div>
                    <p class="credential-note">凭证通过独立表单提交，不进入聊天；留空会沿用服务器已有值。</p>
                    <div class="setup-actions"><el-button :loading="testing" :disabled="busy && !testing" @click="configure(false)">只检测</el-button><el-button type="primary" :loading="saving" :disabled="busy && !saving" @click="configure(true)">{{ active.key === 'wecom' ? '验证并启用' : '验证并保存' }}</el-button></div>
                    <div v-if="result" class="connection-result" :class="result.ok ? 'success' : 'failure'" role="status"><b>{{ result.message }}</b><ul v-if="result.checks?.length"><li v-for="s in result.checks" :key="s">{{ s }}</li></ul><div v-if="result.pending?.length" class="pending-steps"><strong>接下来</strong><ol><li v-for="s in result.pending" :key="s">{{ s }}</li></ol></div></div>
                  </template>
                </template>
              </section>
              <el-button v-if="execution && !executing && active && automaticMode" class="manual" text size="small" @click="manualMode = !manualMode">{{ manualMode ? '收起备用配置' : '展开备用配置' }}</el-button>
            </div>
          </div>

          <button v-show="!atBottom && messages.length" type="button" class="to-bottom" aria-label="回到底部" @click="scrollDown">
            <svg viewBox="0 0 20 20" width="16" height="16"><path d="M10 4.5v11M5.5 11L10 15.5 14.5 11" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" /></svg>
          </button>

          <footer v-if="messages.length || chatting || execution" class="dock">
            <div class="col">
              <Composer ref="composer" v-model="input" v-model:selected-model="selectedModel" v-model:thinking="selectedThinking"
                :attachments="attachments" :models="catalog.runtime?.models || []" :model-catalog="catalog.runtime?.model_catalog || []"
                :disabled="composerBusy" :executing="executing" :uploading="uploading" :can-attach="!!automaticMode && !busy"
                @send="send" @stop="cancelExecution" @attach="businessInput?.click()"
                @files="uploadFiles" @remove="removeAttachment" @options="saveConversationOptions" />
              <p class="foot">小聚按你的真实账号权限办事 · 支持语音输入、交互式图表与 CSV 报表 · 重要操作先请你确认</p>
            </div>
          </footer>
        </div>

        <!-- 右侧可折叠：本会话交付工件与文件墙 -->
        <aside v-if="showInspector && (sessionArtifacts.length || sessionFiles.length)" class="inspector" aria-label="本会话交付工件与文件">
          <div class="insp-hd">
            <b>本会话交付工件</b>
            <button type="button" class="icon" aria-label="收起工件墙" @click="showInspector = false">
              <svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M5.5 5.5l9 9M14.5 5.5l-9 9" /></svg>
            </button>
          </div>
          <div class="insp-body">
            <div v-if="sessionArtifacts.length" class="insp-sec">
              <div class="insp-sec-ttl">图表与报表（{{ sessionArtifacts.length }}）</div>
              <button v-for="art in sessionArtifacts" :key="art.id" type="button" class="insp-item" @click="jumpArtifact(art.id)">
                <span class="insp-tag" :class="art.type">{{ art.type === 'chart' ? 'ECharts 图表' : 'KPI 报表' }}</span>
                <b>{{ art.title }}</b>
                <small v-if="art.subtitle">{{ art.subtitle }}</small>
              </button>
            </div>
            <div v-if="sessionFiles.length" class="insp-sec">
              <div class="insp-sec-ttl">产出与导出文件（{{ sessionFiles.length }}）</div>
              <button v-for="f in sessionFiles" :key="f.key" type="button" class="insp-item" @click="downloadInspectorFile(f)">
                <span class="insp-tag file">文件下载</span>
                <b>{{ f.filename }}</b>
              </button>
            </div>
          </div>
        </aside>
      </div>
    </main>

    <input ref="credentialInput" type="file" accept=".env,.json,.txt" hidden @change="importCredentialFile" />
    <input ref="businessInput" type="file" accept=".xlsx,.xls,.csv,.tsv,.docx,.pptx,.pdf,.txt,.md,.png,.jpg,.jpeg" multiple hidden @change="uploadBusinessFiles" />
    <BusinessMenu v-model="businessMenu" :from="backTo" @pick="fillBusinessPrompt" />

    <el-dialog v-model="bindVisible" title="绑定企业微信个人连接" width="min(400px, 92vw)" :close-on-click-modal="false" @closed="closeBind">
      <div class="bind-body">
        <p class="jc-small jc-muted">用手机企业微信扫描下方二维码，确认授权后本页会自动完成绑定。凭证只保存在你个人的目录，其他成员不可见。</p>
        <div v-loading="!bindQr && bindState !== 'ready'" class="bind-qr">
          <img v-if="bindQr && bindState !== 'ready'" :src="bindQr" alt="企业微信授权二维码" />
          <div v-else-if="bindState === 'ready'" class="bind-ok">绑定成功 · 已开通 {{ bindOperations }} 项操作</div>
        </div>
        <p v-if="bindState === 'pending'" class="jc-small">等待扫码确认… 二维码还剩 {{ bindCountdown }} 秒</p>
        <p v-else-if="bindState === 'ready'" class="jc-small">现在可以在小聚里问「我有哪些待办」「查看我本周的日程」。</p>
        <p v-else class="jc-small bind-error">{{ bindMessage || '二维码已失效，请重新获取' }}</p>
        <a v-if="bindLink && bindState === 'pending'" :href="bindLink" target="_blank" rel="noopener noreferrer" class="jc-small">手机上打不开二维码？点这里打开授权入口 ↗</a>
      </div>
      <template #footer>
        <el-button @click="bindVisible = false">关闭</el-button>
        <el-button v-if="bindState !== 'ready'" type="primary" :loading="bindingLoading" @click="startBind">重新获取二维码</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { deleteRecord } from '@/composables/useRecordDeletion'
import { computed, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, toRefs, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api, { openFile } from '@/api/client'
import { useAuth } from '@/store/auth'
import { useXiaoju } from '@/composables/useXiaoju'
import Composer from './xiaoju/Composer.vue'
import ProcessBlock from './xiaoju/ProcessBlock.vue'
import ThinkingBlock from './xiaoju/ThinkingBlock.vue'
import TaskExtras from './xiaoju/TaskExtras.vue'
import XiaojuMark from './xiaoju/XiaojuMark.vue'
import ReplyContent from './xiaoju/ReplyContent.vue'
import BusinessMenu from './xiaoju/BusinessMenu.vue'

const ICON = (d) => `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`
const SUGGESTIONS = [
  { title: '经营数据 + 交互图表', tag: '可视化', text: '本月新签合同和回款情况汇总，画一张对比柱状图并输出 KPI 报表', icon: ICON('<path d="M4 15.5V9M8 15.5V5M12 15.5v-4M16 15.5V7"/>') },
  { title: '处理我的待办', tag: '高效率', text: '我有哪些待办审批和需要反馈的运营任务', icon: ICON('<rect x="4" y="3.5" width="12" height="13" rx="2"/><path d="M7 8l2 2 4-4M7 13h6"/>') },
  { title: '每日支出与导出', tag: '一键下载', text: '生成今天的每日支出报表，并汇总主要支出项', icon: ICON('<path d="M5 3.5h7l3 3v10H5z M12 3.5v3h3 M8 11h4M8 14h4"/>') },
  { title: '制度与业务问答', tag: '知识库', text: '年休假怎么计算，请假和报销分别要走什么流程', icon: ICON('<path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H10v12H5.5A1.5 1.5 0 0 1 4 14.5z M16 5.5A1.5 1.5 0 0 0 14.5 4H10v12h4.5a1.5 1.5 0 0 0 1.5-1.5z"/>') },
]

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const x = useXiaoju()
provide('xiaoju', reactive(x))
const {
  catalog, loadError, chatting, executing, execution, pollError, manualMode, uploading, attachments, businessInput,
  credentialInput, lastInstruction, automaticMode, STATE_LABELS, busy, input, messages, conversations, sessionId,
  selectedModel, selectedThinking, composerBusy, active, form, result, workConfig, workTest, scrollArea, localAddress,
  bindVisible, bindQr, bindState, bindMessage, bindLink, bindOperations, bindCountdown, bindingLoading, taskCache,
  testing, saving, working,
} = toRefs(reactive(x))
const { startBind, closeBind, unbindCli, scrollDown, connectorName, loadCatalog, selectProvider, ask, newConversation,
  loadConversation, forkConversation, saveConversationOptions, downloadWorkspace, cancelExecution, uploadFiles,
  uploadBusinessFiles, importCredentialFile, navigate, copy, downloadConfig, prepareWorkbuddy, generateCallback,
  copyCallback, configure, init, dispose, loadTask, refreshConversations } = x

const composer = ref()
const businessMenu = ref(false)
const showInspector = ref(false)
const pinging = ref(false)
const pingState = ref(null)
const keyword = ref('')
const sideOpen = ref(false)
const sideCollapsed = ref(localStorage.getItem('xj_side') === '0')
const atBottom = ref(true)
const copiedReply = ref(-1)
let copyTimer
const isMac = /Mac|iPhone|iPad/.test(navigator.platform)
const backTo = computed(() => (typeof route.query.from === 'string' && route.query.from.startsWith('/') ? route.query.from : '/'))
const firstName = computed(() => auth.profile?.name?.slice(-2) || '你好')
const greeting = computed(() => { const h = new Date().getHours(); return h < 11 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好' })
const currentTitle = computed(() => conversations.value.find((c) => c.id === sessionId.value)?.title || (messages.value.length ? '对话' : '新对话'))

const currentModelMeta = computed(() => {
  const list = catalog.value.runtime?.model_catalog || []
  const id = selectedModel.value || catalog.value.runtime?.model || ''
  return list.find((m) => m.id === id) || { id, name: shortModelName(id), vendor: '' }
})

function shortModelName(id) {
  const list = catalog.value.runtime?.model_catalog || []
  const hit = list.find((m) => m.id === id)
  return hit?.name || String(id || '').replace(/^deepseek-/, 'DeepSeek ').replace(/^claude-/, 'Claude ')
}

async function pingModel() {
  if (pinging.value) return
  pinging.value = true
  try {
    const res = await api.post('/assistant/ping', { model: selectedModel.value || null }, { silent: true })
    pingState.value = res
    if (res.reachable) ElMessage.success(`${shortModelName(res.model)} 连通正常（${res.latency_ms}ms）`)
    else ElMessage.warning(`模型暂未连通：${res.error || '请检查网关或账号状态'}`)
  } catch (err) {
    ElMessage.warning(err.message || '模型探活失败')
  } finally {
    pinging.value = false
  }
}

const groups = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const now = new Date(); const day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000
  const buckets = [['今天', day0], ['昨天', day0 - 86400], ['近 7 天', day0 - 6 * 86400], ['更早', -Infinity]]
  const out = buckets.map(([label]) => ({ label, items: [] }))
  for (const c of conversations.value) {
    if (kw && !(c.title || '').toLowerCase().includes(kw)) continue
    const t = c.updated_at || c.created_at || 0
    out[buckets.findIndex(([, start]) => t >= start)].items.push(c)
  }
  return out.filter((g) => g.items.length)
})

function taskFor(m) {
  if (!m.task_id) return null
  if (execution.value?.id === m.task_id) return execution.value
  return taskCache.value[m.task_id] || null
}

const allLoadedTasks = computed(() => {
  const map = new Map()
  for (const m of messages.value) {
    const t = taskFor(m)
    if (t?.id) map.set(t.id, t)
  }
  if (execution.value?.id) map.set(execution.value.id, execution.value)
  return [...map.values()]
})

const sessionArtifacts = computed(() => {
  const map = new Map()
  for (const t of allLoadedTasks.value) {
    for (const a of t.artifacts || []) map.set(a.id, a)
  }
  return [...map.values()]
})

const sessionFiles = computed(() => {
  const map = new Map()
  for (const t of allLoadedTasks.value) {
    for (const r of t.business_results || []) {
      for (const f of r.files || []) {
        if (f.url) map.set(f.url, { ...f, key: f.url, filename: f.filename || f.name || '导出文件', sessionId: t.session_id })
      }
    }
    for (const f of t.workspace_files || []) {
      map.set(`ws:${f.path}`, { ...f, key: `ws:${f.path}`, filename: f.path.split('/').pop(), workspace: true, sessionId: t.session_id })
    }
  }
  return [...map.values()]
})

function jumpArtifact(id) {
  const el = document.getElementById(`artifact-${id}`)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
}
function downloadInspectorFile(f) {
  if (f.workspace) downloadWorkspace(f, f.sessionId)
  else openFile(f.url)
}

const liveTurn = computed(() => (chatting.value || executing.value || execution.value) &&
  !(execution.value && messages.value.some((m) => m.role === 'assistant' && m.task_id === execution.value.id)) &&
  messages.value[messages.value.length - 1]?.role === 'user')

function send() { ask(); nextTick(() => composer.value?.focus()) }
function fillBusinessPrompt(prompt) {
  input.value = input.value.trim() ? `${input.value.trim()}\n${prompt}` : prompt
  nextTick(() => composer.value?.focus())
}
async function copyReply(text, index) {
  try {
    await navigator.clipboard.writeText(text)
    copiedReply.value = index
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copiedReply.value = -1 }, 1800)
  } catch { ElMessage.warning('复制失败，请选中文字后复制。') }
}
function exportReport(text, ext) {
  const title = `小聚交付报告-${new Date().toISOString().slice(0, 10)}`
  const safeHtml = String(text || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  const body = ext === 'md'
    ? String(text || '')
    : `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>${title}</title><style>body{font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;max-width:860px;margin:40px auto;padding:0 24px;line-height:1.85;color:#1d1f24;background:#fff}h1{font-size:22px;color:#1b3275;border-left:4px solid #1b3275;padding-left:12px}.meta{color:#7b7e86;font-size:12px;margin-bottom:24px}.body{white-space:pre-wrap;font-size:14.5px}@media print{body{margin:16px auto}}</style></head><body><h1>${title}</h1><div class="meta">由广东聚成数智统一工作台 · 小聚导出</div><div class="body">${safeHtml}</div></body></html>`
  const blob = new Blob([body], { type: ext === 'md' ? 'text/markdown;charset=utf-8' : 'text/html;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${title}.${ext}`
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

function removeAttachment(id) { attachments.value = attachments.value.filter((f) => f.id !== id) }
function startNew() {
  if (busy.value) return
  newConversation()
  sideOpen.value = false
  showInspector.value = false
  if (route.params.id) router.push({ name: 'xiaoju', query: route.query.from ? { from: route.query.from } : {} })
  nextTick(() => composer.value?.focus())
}
function openConv(id) {
  sideOpen.value = false
  if (id !== sessionId.value) router.push({ name: 'xiaoju', params: { id }, query: route.query.from ? { from: route.query.from } : {} })
}
const conversationRemoval = row => !busy.value && !row.active_task_id && {
  endpoint: '/assistant/sessions/' + row.id, name: row.title, title: '删除对话',
  onDeleted: () => {
    if (row.id === sessionId.value) startNew()
    return refreshConversations()
  },
}
async function onConvCmd(c, cmd) {
  if (cmd === 'fork') {
    if (c.id !== sessionId.value) await loadConversation(c.id)
    await forkConversation()
  } else if (cmd === 'compact') ask('压缩当前对话', false, 'compact')
  else if (cmd === 'remove') deleteRecord(conversationRemoval(c))
}
const toggleSide = () => { sideCollapsed.value = !sideCollapsed.value; localStorage.setItem('xj_side', sideCollapsed.value ? '0' : '1') }
const openSide = () => { if (window.innerWidth < 900) sideOpen.value = true; else toggleSide() }
function onScroll() {
  const el = scrollArea.value
  if (el) atBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

watch(selectedModel, () => { pingState.value = null })
watch(sessionId, (id) => {
  if (id && route.params.id !== id) router.replace({ name: 'xiaoju', params: { id }, query: route.query.from ? { from: route.query.from } : {} })
})
watch(() => route.params.id, (id) => {
  if (id && id !== sessionId.value && !busy.value) loadConversation(String(id))
  else if (!id && sessionId.value && !busy.value) newConversation()
})
watch(() => messages.value.length, (n) => { if (!n) atBottom.value = true; else if (atBottom.value) scrollDown() })
watch(() => [execution.value?.partial_text, execution.value?.partial_thinking, execution.value?.artifacts?.length], () => { if (atBottom.value) scrollDown() })

function onKey(e) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); startNew() }
  else if (e.key === '/' && !['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) { e.preventDefault(); composer.value?.focus() }
}
onMounted(async () => {
  window.addEventListener('keydown', onKey)
  await init(route.params.id ? String(route.params.id) : '')
  nextTick(() => composer.value?.focus())
})
onBeforeUnmount(() => { window.removeEventListener('keydown', onKey); clearTimeout(copyTimer); dispose() })
watch(() => auth.profile?.id, (id, old) => { if (old && id !== old) { dispose(); router.replace({ name: 'xiaoju' }); refreshConversations() } })
</script>

<style scoped>
.xj { --side-w: 256px; --jc-ink: #1d1f24; --jc-ink-2: #4a4d55; --jc-ink-3: #77787e; --jc-line: #e5e2da; --jc-line-2: #efece6; --jc-surface-2: #f7f6f2; display: flex; height: 100vh; height: 100dvh; overflow: hidden; background: #fff; color: var(--jc-ink); -webkit-font-smoothing: antialiased; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
.xj :focus-visible:not(input):not(textarea) { outline: 2px solid var(--jc-brand); outline-offset: 3px; }
/* ---------- 侧栏 ---------- */
.side { width: var(--side-w); flex-shrink: 0; display: flex; flex-direction: column; gap: 6px; padding: 12px 10px; background: #f8f7f3; border-right: 1px solid var(--jc-line-2); transition: width .2s, padding .2s, opacity .2s; overflow: hidden; }
.side-collapsed .side { width: 0; padding-left: 0; padding-right: 0; opacity: 0; border-right: 0; }
.side-hd { display: flex; align-items: center; justify-content: space-between; padding: 2px 4px 8px; }
.brand { display: flex; align-items: center; gap: 8px; border: 0; background: transparent; color: var(--jc-ink); font: inherit; cursor: pointer; padding: 4px; border-radius: 8px; }
.brand b { font-size: 17px; font-weight: 600; letter-spacing: .2px; }
.brand-tag { padding: 1px 6px; border-radius: 999px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 10.5px; font-weight: 600; }
.mark { display: grid; place-items: center; width: 28px; height: 28px; border-radius: 9px; background: linear-gradient(135deg, var(--jc-brand), #2c4fa8); color: #fff; box-shadow: 0 2px 8px rgba(27, 50, 117, .2); }
.icon { position: relative; display: grid; place-items: center; width: 32px; height: 32px; border: 0; border-radius: 8px; background: transparent; color: var(--jc-ink-3); cursor: pointer; }
.icon:hover:not(:disabled) { background: rgba(20, 24, 40, .06); color: var(--jc-ink); }
.icon.active { background: var(--jc-brand-50); color: var(--jc-brand); }
.icon:disabled { opacity: .4; cursor: not-allowed; }
.new { display: flex; align-items: center; gap: 8px; padding: 9px 12px; border: 1px solid var(--jc-line); border-radius: 10px; background: var(--jc-surface); color: var(--jc-ink); font: inherit; font-size: 14px; cursor: pointer; box-shadow: 0 1px 2px rgba(20, 24, 40, .04); }
.new:hover:not(:disabled) { border-color: color-mix(in srgb, var(--jc-brand) 40%, var(--jc-line)); }
.new:disabled { opacity: .55; cursor: not-allowed; }
.new kbd { margin-left: auto; color: var(--jc-ink-3); font: 11px/1 var(--jc-font, inherit); }
.search { display: flex; align-items: center; gap: 6px; margin: 4px 0 2px; padding: 0 10px; height: 32px; border-radius: 8px; color: var(--jc-ink-3); }
.search:focus-within { background: var(--jc-surface); box-shadow: inset 0 0 0 1px var(--jc-line); }
.search input { flex: 1; min-width: 0; border: 0; outline: none; background: transparent; color: var(--jc-ink); font: inherit; font-size: 13px; }
.list { flex: 1; min-height: 0; overflow-y: auto; margin: 0 -4px; padding: 0 4px; }
.gl { padding: 12px 10px 4px; color: var(--jc-ink-3); font-size: 11px; letter-spacing: .3px; }
.conv { position: relative; display: flex; align-items: center; border-radius: 8px; }
.conv:hover, .conv.on { background: rgba(20, 24, 40, .055); }
.conv.on { background: #eae7df; }
.ct { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; padding: 7px 10px; border: 0; background: transparent; color: var(--jc-ink-2); font: inherit; font-size: 13px; text-align: left; cursor: pointer; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.conv.on .ct { color: var(--jc-ink); font-weight: 500; }
.live { flex-shrink: 0; width: 6px; height: 6px; border-radius: 50%; background: var(--jc-brand); animation: pulse 1.2s infinite; }
.more { width: 26px; height: 26px; margin-right: 4px; border: 0; border-radius: 6px; background: transparent; color: var(--jc-ink-3); font-size: 15px; line-height: 1; cursor: pointer; opacity: 0; }
.conv:hover .more, .conv.on .more { opacity: 1; }
.more:hover { background: rgba(20, 24, 40, .08); color: var(--jc-ink); }
.none { padding: 20px 10px; color: var(--jc-ink-3); font-size: 12px; text-align: center; }
.side-ft { display: flex; flex-direction: column; gap: 4px; padding-top: 8px; border-top: 1px solid var(--jc-line-2); }
.cli { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 8px 10px; border: 0; border-radius: 8px; background: transparent; color: var(--jc-ink-2); font: inherit; font-size: 12px; text-align: left; cursor: pointer; }
button.cli:hover { background: rgba(20, 24, 40, .055); }
.cli i { width: 7px; height: 7px; border-radius: 50%; background: var(--jc-warn); }
.cli i.ok { background: var(--jc-up); }
.cli span { flex-basis: 100%; padding-left: 13px; color: var(--jc-ink-3); font-size: 11px; }
.cli.on { cursor: default; }
.link { margin-left: auto; border: 0; background: transparent; color: var(--jc-ink-3); font: inherit; font-size: 11px; cursor: pointer; }
.link:hover { color: var(--jc-down); }
.back { display: flex; align-items: center; gap: 6px; padding: 8px 10px; border: 0; border-radius: 8px; background: transparent; color: var(--jc-ink-3); font: inherit; font-size: 12px; cursor: pointer; }
.back:hover { background: rgba(20, 24, 40, .055); color: var(--jc-ink); }
.scrim { display: none; }

/* ---------- 主区 ---------- */
.main { position: relative; flex: 1; min-width: 0; display: flex; flex-direction: column; }
.top { display: flex; align-items: center; gap: 8px; height: 58px; padding: 0 20px; flex-shrink: 0; border-bottom: 1px solid var(--jc-line-2); background: rgba(255, 255, 255, .94); }
.menu { display: none; }
.side-collapsed .menu { display: grid; }
.title { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 14px; font-weight: 500; color: var(--jc-ink-2); }
.model-pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border: 1px solid var(--jc-line);
  border-radius: 999px; background: var(--jc-surface-2); color: var(--jc-ink); font-size: 11.5px; font-weight: 500; white-space: nowrap;
}
.model-pill i { width: 6px; height: 6px; border-radius: 50%; background: var(--jc-up); }
.model-pill i.err { background: var(--jc-down); }
.model-pill small { color: var(--jc-up); font-size: 11px; }
.ready { display: inline-flex; align-items: center; gap: 6px; padding: 3px 0; color: var(--jc-ink-3); font-size: 11px; white-space: nowrap; }
.ready i { width: 6px; height: 6px; border-radius: 50%; background: var(--jc-up); }
.insp-count {
  position: absolute; top: 2px; right: 2px; min-width: 14px; height: 14px; padding: 0 3px;
  border-radius: 999px; background: var(--jc-brand); color: #fff; font-size: 9.5px; line-height: 14px; text-align: center;
}

.stage { flex: 1; min-height: 0; display: flex; }
.stage-center { position: relative; flex: 1; min-width: 0; display: flex; flex-direction: column; }
.scroll { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scroll-behavior: smooth; }
.col { width: 100%; max-width: 880px; margin: 0 auto; padding: 0 32px; }
.scroll .col { padding-top: 18px; padding-bottom: 44px; }
.dock { flex-shrink: 0; padding: 8px 0 max(12px, env(safe-area-inset-bottom)); background: #fff; }
.foot { margin: 9px 0 0; color: var(--jc-ink-3); font-size: 11px; line-height: 1.5; text-align: center; }
.to-bottom { position: absolute; left: 50%; bottom: 128px; transform: translateX(-50%); display: grid; place-items: center; width: 34px; height: 34px; border: 1px solid var(--jc-line); border-radius: 50%; background: var(--jc-surface); color: var(--jc-ink-2); box-shadow: 0 4px 14px rgba(20, 24, 40, .1); cursor: pointer; z-index: 2; }

/* ---------- 右侧工件墙 ---------- */
.inspector {
  width: 288px; flex-shrink: 0; display: flex; flex-direction: column;
  border-left: 1px solid var(--jc-line-2); background: #faf9f6;
}
.insp-hd { display: flex; align-items: center; justify-content: space-between; padding: 12px 14px; border-bottom: 1px solid var(--jc-line-2); font-size: 13px; }
.insp-body { flex: 1; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; gap: 16px; }
.insp-sec-ttl { font-size: 11px; font-weight: 600; color: var(--jc-ink-3); margin-bottom: 8px; letter-spacing: .04em; }
.insp-item {
  width: 100%; display: flex; flex-direction: column; align-items: flex-start; gap: 4px;
  padding: 10px 11px; margin-bottom: 8px; border: 1px solid var(--jc-line); border-radius: 10px;
  background: var(--jc-surface); color: var(--jc-ink); font: inherit; text-align: left; cursor: pointer;
  transition: border-color .14s, transform .1s;
}
.insp-item:hover { border-color: var(--jc-brand); transform: translateY(-1px); }
.insp-item b { font-size: 12.5px; font-weight: 600; line-height: 1.4; }
.insp-item small { color: var(--jc-ink-3); font-size: 11px; }
.insp-tag { padding: 1px 7px; border-radius: 999px; font-size: 10.5px; font-weight: 500; }
.insp-tag.chart { background: var(--jc-brand-50); color: var(--jc-brand); }
.insp-tag.table { background: var(--jc-up-bg); color: var(--jc-up); }
.insp-tag.file { background: var(--jc-warn-bg); color: var(--jc-warn); }

/* ---------- 空对话 ---------- */
.hero { display: flex; flex-direction: column; align-items: center; min-height: calc(100dvh - 140px); justify-content: center; padding: 20px 0 44px; text-align: center; }
.hero-mark { display: grid; place-items: center; width: 56px; height: 56px; margin-bottom: 14px; border-radius: 18px; background: linear-gradient(135deg, var(--jc-brand), #2c4fa8); color: #fff; box-shadow: 0 10px 26px rgba(27, 50, 117, .26); }
.hero-pills { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-bottom: 12px; }
.hero-pills span { padding: 3px 10px; border-radius: 999px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 11.5px; font-weight: 500; }
.hero h1 { margin: 0; font-size: 30px; font-weight: 600; letter-spacing: -.5px; }
.hero > p { margin: 10px 0 24px; max-width: 600px; color: var(--jc-ink-3); font-size: 14px; line-height: 1.7; }
.hero :deep(.composer) { width: 100%; text-align: left; }
.cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; width: 100%; margin-top: 18px; }
.card { display: grid; grid-template-columns: auto 1fr; grid-template-rows: auto auto; column-gap: 11px; row-gap: 3px; align-items: center; padding: 13px 15px; border: 1px solid var(--jc-line-2); border-radius: 13px; background: var(--jc-surface); color: var(--jc-ink); font: inherit; text-align: left; cursor: pointer; transition: border-color .15s, transform .1s, box-shadow .15s; }
.card:hover:not(:disabled) { border-color: color-mix(in srgb, var(--jc-brand) 38%, var(--jc-line)); box-shadow: 0 5px 18px rgba(27, 50, 117, .07); transform: translateY(-1px); }
.card:disabled { opacity: .55; cursor: not-allowed; }
.ci { grid-row: span 2; display: grid; place-items: center; width: 36px; height: 36px; border-radius: 10px; background: var(--jc-brand-50); color: var(--jc-brand); }
.card-hd { display: flex; align-items: center; gap: 6px; }
.card-hd b { font-size: 13.5px; font-weight: 600; }
.card-hd em { font-style: normal; padding: 0 6px; border-radius: 4px; background: var(--jc-surface-2); color: var(--jc-ink-3); font-size: 10.5px; line-height: 17px; }
.card-txt { color: var(--jc-ink-3); font-size: 12px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.conn { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; margin-top: 22px; }
.cn { display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px; border: 1px solid var(--jc-line-2); border-radius: 999px; background: transparent; color: var(--jc-ink-2); font: inherit; font-size: 12px; cursor: pointer; }
.cn:hover:not(:disabled) { background: var(--jc-surface); border-color: var(--jc-line); }
.cn i { width: 6px; height: 6px; border-radius: 50%; background: var(--jc-ink-3); }
.cn.ok i { background: var(--jc-up); }
.cn span { color: var(--jc-ink-3); }
.notice { margin-top: 16px; color: var(--jc-warn); font-size: 12px; }
.notice a { margin-left: 6px; cursor: pointer; }
.load-err { padding: 80px 0; text-align: center; color: var(--jc-ink-3); }

/* ---------- 消息 ---------- */
.turn { display: flex; margin: 0 0 34px; }
.turn.user { justify-content: flex-end; margin: 8px 0 26px; }
.bubble { max-width: min(620px, 85%); padding: 11px 18px; border-radius: 22px 22px 6px 22px; background: #f2f1ec; color: var(--jc-ink); font-size: 15.5px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.turn.ai { align-items: flex-start; }
.ai-body { flex: 1; min-width: 0; }
.typing { display: flex; padding: 12px 0; }
.typing i { width: 9px; height: 9px; border-radius: 50%; background: var(--jc-brand); animation: pulse 1.2s infinite ease-in-out; }
@keyframes pulse { 50% { opacity: .35; } }
.links { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.links button { padding: 6px 12px; border: 1px solid var(--jc-line); border-radius: 999px; background: var(--jc-surface); color: var(--jc-ink-2); font: inherit; font-size: 12px; cursor: pointer; }
.links button:hover:not(:disabled) { border-color: var(--jc-brand); color: var(--jc-brand); }
.acts { display: flex; align-items: center; flex-wrap: wrap; gap: 2px; margin-top: 12px; margin-left: -6px; padding-top: 8px; border-top: 1px solid var(--jc-line-2); }
.acts button { display: grid; place-items: center; width: 30px; height: 30px; padding: 5px; border: 0; border-radius: 8px; background: transparent; color: var(--jc-ink-3); cursor: pointer; }
.acts button:hover { background: rgba(20, 24, 40, .06); color: var(--jc-ink); }
.act-metrics { margin-left: auto; color: var(--jc-ink-3); font-size: 11.5px; padding-left: 8px; }
.manual { margin: 0 0 10px 38px; }

/* ---------- 旧版接入表单（模型不可用时的兜底） ---------- */
.setup-card { margin: 8px 0 18px 38px; padding: 20px; border: 1px solid var(--jc-line); border-radius: 12px; background: var(--jc-surface); font-size: 13px; }
.setup-heading { display: flex; align-items: center; justify-content: space-between; }
.setup-heading h3 { margin: 5px 0 0; font-family: var(--jc-font-serif); font-size: 20px; font-weight: 500; }
.setup-heading a { font-size: 12px; color: var(--jc-brand); }
.section-label { font-size: 12px; color: var(--jc-ink-3); }
.setup-summary { color: var(--jc-ink-3); font-size: 12px; line-height: 1.8; margin: 12px 0; }
.setup-steps { padding-left: 20px; margin: 12px 0; font-size: 12px; line-height: 1.9; }
.scope-note { padding: 12px; background: var(--jc-surface-2); border-left: 2px solid var(--jc-brand); font-size: 12px; line-height: 1.8; margin: 12px 0 16px; }
.callback-info { padding: 12px; background: var(--jc-surface-2); border: 1px solid var(--jc-line-2); border-radius: 6px; margin: 12px 0 18px; }
.callback-info code { display: block; overflow-wrap: anywhere; margin: 8px 0 10px; font-size: 11px; }
.field-hint, .credential-note { font-size: 11px; line-height: 1.7; color: var(--jc-ink-3); }
.setup-actions, .callback-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.setup-actions :deep(.el-button), .callback-actions :deep(.el-button) { margin-left: 0; }
.workbuddy-output pre { padding: 12px; margin: 10px 0; border-radius: 8px; background: #202637; color: #e9e5dc; font: 11px/1.7 var(--jc-font); white-space: pre-wrap; overflow-wrap: anywhere; }
.output-heading { display: flex; justify-content: space-between; font-size: 12px; }
.connection-result { margin-top: 16px; padding: 12px; border: 1px solid var(--jc-line); border-radius: 8px; font-size: 12px; line-height: 1.8; }
.connection-result.success { border-left: 3px solid var(--jc-up); }
.connection-result.failure { border-left: 3px solid var(--jc-down); }
.bind-body { font-size: 12px; line-height: 1.8; }
.bind-qr { display: grid; place-items: center; min-height: 210px; margin: 14px 0; }
.bind-qr img { width: 210px; height: 210px; padding: 8px; border: 1px solid var(--jc-line-2); border-radius: 8px; background: #fff; }
.bind-ok { padding: 16px 20px; border-radius: 8px; background: var(--jc-up-bg); color: var(--jc-up); font-size: 13px; }
.bind-error { color: var(--jc-down); }

/* ---------- 手机 / 窄屏 ---------- */
@media (max-width: 1100px) { .inspector { display: none; } }
@media (max-width: 900px) {
  .side { position: fixed; z-index: 30; top: 0; bottom: 0; left: 0; width: 280px; padding: 12px 10px; opacity: 1; transform: translateX(-100%); transition: transform .22s ease; box-shadow: 0 0 40px rgba(20, 24, 40, .18); border-right: 0; }
  .side-collapsed .side { width: 280px; padding: 12px 10px; opacity: 1; }
  .side-open .side { transform: none; }
  .side-open .scrim { display: block; position: fixed; inset: 0; z-index: 25; background: rgba(20, 24, 40, .3); }
  .menu { display: grid; }
  .col { padding: 0 20px; }
  .cards { grid-template-columns: 1fr; }
  .card:nth-child(n + 3) { display: none; }
  .hero h1 { font-size: 24px; }
  .bubble { font-size: 15px; }
  .ready, .model-pill, .ping-btn { display: none; }
  .setup-card, .manual { margin-left: 0; }
  .to-bottom { bottom: 118px; }
}
@media (max-width: 640px) { .top { height: 52px; padding: 0 12px; } .col { padding: 0 16px; } .scroll .col { padding-top: 8px; } .turn { margin-bottom: 28px; } .foot { font-size: 10px; } .act-metrics { display: none; } }
@media (hover: none) { .more { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .scroll { scroll-behavior: auto; } .side { transition: none; } .typing i, .live { animation: none; } }
</style>
