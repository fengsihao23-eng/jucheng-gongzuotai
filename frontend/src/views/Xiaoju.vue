<!-- 小聚独立工作区 -->
<template>
  <div class="xj" :class="{ 'side-open': sideOpen, 'side-collapsed': sideCollapsed, 'inspector-open': panelOpen }">
    <aside class="side" aria-label="小聚对话列表">
      <div class="side-hd">
        <button type="button" class="brand" title="返回工作台" @click="router.push(backTo)">
          <XiaojuMark :size="24" /><b>小聚</b>
          <span class="brand-tag">工作助手</span>
        </button>
        <button type="button" class="icon" title="收起侧栏" aria-label="收起侧栏" @click="toggleSide">
          <svg viewBox="0 0 20 20" width="18" height="18"><rect x="3" y="4" width="14" height="12" rx="2.5" fill="none" stroke="currentColor" stroke-width="1.4" /><path d="M8 4v12" stroke="currentColor" stroke-width="1.4" /></svg>
        </button>
      </div>
      <button type="button" class="new" :disabled="composerBusy" @click="startNew">
        <svg viewBox="0 0 20 20" width="16" height="16"><path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" /></svg>
        新对话<kbd>{{ isMac ? '⌘' : 'Ctrl' }} K</kbd>
      </button>
      <div class="search">
        <svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><circle cx="9" cy="9" r="5" fill="none" stroke="currentColor" stroke-width="1.5" /><path d="M13 13l3.5 3.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>
        <input v-model="keyword" placeholder="搜索对话" aria-label="搜索对话" />
      </div>
      <button v-if="attentionCount || attentionOnly" class="attention" type="button" :aria-pressed="attentionOnly" @click="attentionOnly = !attentionOnly">
        <span>{{ attentionOnly ? '查看全部对话' : '待我处理' }}</span><b>{{ attentionCount }}</b>
      </button>
      <nav class="list">
        <template v-for="g in groups" :key="g.label">
          <div class="gl">{{ g.label }}</div>
          <div v-for="c in g.items" :key="c.id" v-record-delete="conversationRemoval(c)" class="conv" :class="{ on: c.id === sessionId }">
            <button type="button" class="ct" :title="c.title" :disabled="composerBusy && c.id !== sessionId" @click="openConv(c.id)">
              <i v-if="c.active_task_id" class="conversation-dot" title="正在执行" /><span>{{ c.title || '新对话' }}</span>
              <small v-if="c.pending">{{ Object.values(c.pending).includes('confirm') ? '待确认' : '待选择' }}</small>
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
        <div v-if="verifiedConnection(catalog.wecom_cli)" class="cli on">
          <i class="ok" />企业微信个人连接 · {{ catalog.wecom_cli.operations }} 项
          <button type="button" class="link" @click="unbindCli">解除</button>
        </div>
        <WecomImport v-else-if="catalog.wecom_cli" v-slot="{ open }" destination="connect" @connected="x.connectedWecom" @blocked="x.connectedWecom">
          <button type="button" class="cli" @click="open"><i />核对企业微信<span>{{ personalStatus }}</span></button>
        </WecomImport>
        <button v-if="auth.hasSection('workspace', 'xiaoju_governance')" type="button" class="side-link" @click="router.push('/xiaoju-governance')">
          <el-icon><DataAnalysis /></el-icon>
          <span>{{ auth.profile?.is_admin ? '治理观测与早报' : '我的主动早报' }}</span>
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
        <button v-if="automaticMode" type="button" class="model-pill" :disabled="pinging" title="检查模型连接" @click="pingModel">
          <i :class="{ err: pingState && !pingState.reachable, verified: pingState?.reachable }" />
          <span>{{ pinging ? '检查中…' : currentModelMeta.name }}</span>
          <small v-if="pingState?.reachable">{{ pingState.latency_ms }} ms</small>
        </button>
        <KnowledgeShare v-if="auth.hasMenu('kb')" v-slot="{open}" from-chat
          :ask-disabled="busy || !!input.trim() || !!attachments.length || !!x.reference.value" @ask="askShared">
          <button ref="shareTrigger" type="button" hidden @click="open()" />
        </KnowledgeShare>
        <el-dropdown trigger="click" @command="onToolCmd">
          <button type="button" class="bar-action tools-entry" aria-label="小聚工具" title="知识图谱、个人记忆、小聚整理与跨部门申请">
            <el-icon><MagicStick /></el-icon><span>工具</span>
            <b v-if="organizer?.pending" class="tool-badge">{{ organizer.pending }}</b>
            <i v-else-if="automaticMode && useMemory" class="mem-dot on" aria-hidden="true" />
          </button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item v-if="automaticMode" command="memory">
                <span class="xj-dd-row"><i class="xj-dd-dot" :class="{ on: useMemory }" />个人长期记忆<small class="xj-dd-sub">{{ useMemory ? '已启用' : '已暂停' }}</small></span>
              </el-dropdown-item>
              <el-dropdown-item v-if="auth.hasMenu('kb')" command="wiki">
                <span class="xj-dd-row"><el-icon><Share /></el-icon>知识图谱 Wiki 与体检</span>
              </el-dropdown-item>
              <el-dropdown-item v-if="auth.hasSection('workspace', 'organizer')" command="organize">
                <span class="xj-dd-row"><el-icon><MagicStick /></el-icon>小聚整理<small v-if="organizer?.pending" class="xj-dd-sub warn">{{ organizer.pending }} 待处理</small></span>
              </el-dropdown-item>
              <el-dropdown-item v-if="auth.hasMenu('kb')" command="share" divided>
                <span class="xj-dd-row"><el-icon><Connection /></el-icon>跨部门资料申请</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <button v-if="automaticMode" type="button" class="bar-action ready" :disabled="composerBusy" @click="businessMenu = true">
          <el-icon><Grid /></el-icon>能办什么
        </button>
        <button type="button" class="bar-action" aria-label="对话文件" :aria-pressed="panelOpen" @click="panelOpen ? x.closePreview() : x.openPreview()">
          <el-icon><FolderOpened /></el-icon>文件<span v-if="sessionFiles.length + sessionArtifacts.length" class="count-badge">{{ sessionFiles.length + sessionArtifacts.length }}</span>
        </button>
        <button v-if="messages.length" type="button" class="icon" title="新对话" aria-label="新对话" :disabled="composerBusy" @click="startNew">
          <svg viewBox="0 0 20 20" width="17" height="17"><path d="M11.5 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h8a1.5 1.5 0 0 0 1.5-1.5V8.5M9 11l6.5-6.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" /></svg>
        </button>
      </header>

      <PersonaBar
        v-if="automaticMode && !opening && !restoring && (messages.length || chatting || execution)"
        v-model="selectedPersonaId"
        mode="compact"
        :disabled="composerBusy"
        @select="onSelectPersona"
      />
      <Organizer v-if="auth.hasSection('workspace', 'organizer')" ref="organizer" module-key="xiaoju" :quiet="!!messages.length || panelOpen" />
      <div class="stage">
        <div class="stage-center" :inert="panelOpen && x.expanded.value">
          <div ref="scrollArea" class="scroll" @scroll="onScroll">
            <div class="col">
              <div v-if="loadError" class="load-err"><p>暂时无法连接小聚。</p><el-button @click="loadCatalog">重新加载</el-button></div>

              <div v-else-if="opening || restoring" class="load-err" role="status">正在读取对话…</div>
              <section v-else-if="!messages.length && !chatting && !execution" class="hero">
                <div class="hello">
                  <div class="hero-mark"><XiaojuMark :size="42" /></div>
                  <h1>{{ greeting }}，{{ firstName }}</h1>
                </div>
                <p>{{ attachments.length ? '点击文件名可预览原件，选好工作表或页码后再提问。' : automaticMode ? '可以查资料、处理文件、做方案，也能帮你办理工作台业务。' : rosterOnly ? '当前可在本地核对员工档案，请添加登记表或填写资料。' : '当前可查询工作台入口和系统连接。' }}</p>
                <Composer ref="composer" v-model="input" v-model:selected-model="selectedModel" v-model:thinking="selectedThinking" hero
                  :attachments="attachments" :models="catalog.runtime?.models || []" :model-catalog="catalog.runtime?.model_catalog || []"
                  :disabled="composerBusy" :executing="executing" :uploading="uploading" :can-attach="!!(automaticMode || rosterOnly) && !busy && !x.restricted.value"
                  @send="send" @stop="cancelExecution" @attach="businessInput?.click()"
                  @files="uploadFiles" @remove="removeAttachment" @options="saveConversationOptions" />
                <PersonaBar
                  v-if="automaticMode && !attachments.length"
                  v-model="selectedPersonaId"
                  mode="hero"
                  :disabled="composerBusy"
                  @select="onSelectPersona"
                  @pick-example="pickPersonaExample"
                />
                <IndependentActions v-if="automaticMode && !attachments.length" @focus-input="focusInput" />
                <div v-if="(automaticMode || rosterOnly) && !attachments.length" class="cards">
                  <button v-for="s in suggestions" :key="s.title" type="button" class="card" :disabled="busy" @click="chooseSuggestion(s)">
                    <span class="ci"><el-icon :size="19"><component :is="s.icon" /></el-icon></span>
                    <b>{{ s.title }}</b>
                    <span class="card-txt">{{ s.desc }}</span>
                    <el-icon class="card-arrow"><TopRight /></el-icon>
                  </button>
                </div>
                <div v-if="!attachments.length" class="conn">
                  <button v-for="c in connectorCards" :key="c.key" type="button" class="cn connector-tile" :class="{ ok: c.state === 'connected' || c.state === 'ready' }" :disabled="busy" @click="openConnector(c.key)">
                    <i />{{ c.name }}<span>{{ c.can_configure ? c.state_label : '查看说明' }}</span>
                  </button>
                </div>
                <p v-if="catalog.wecom_cli?.requires_password_change" class="notice">请先在个人中心修改密码，再连接本人企业微信。<a @click="navigate('/account')">去修改密码</a></p>
              </section>

              <!-- 消息流 -->
              <template v-for="(m, i) in messages" :key="i">
                <p v-if="m.role === 'user' && m.text === x.continuation" class="resume-note">已确认上一步，继续办理</p>
                <div v-else-if="m.role === 'user'" class="turn user">
                  <div class="bubble">{{ m.text }}</div>
                  <FileCards v-if="m.attachments?.length" :files="m.attachments.map(uploadFile)" right />
                </div>
                <article v-else class="turn ai" aria-label="小聚的回复">
                  <div class="ai-body">
                    <div class="reply-hd"><XiaojuMark :size="20" /><b>小聚</b></div>
                    <ProcessBlock v-if="taskFor(m)" :task="taskFor(m)" :live="false" :labels="STATE_LABELS">
                      <ThinkingBlock v-if="taskFor(m)?.thinking" :thinking="taskFor(m).thinking" />
                      <TaskExtras :task="taskFor(m)" part="outcomes" />
                    </ProcessBlock>
                    <p v-if="m.shared_read_only || taskFor(m)?.shared_read_only" class="shared-text" data-audit-private>{{ x.readable.value ? taskFor(m)?.message || m.text : '当前授权未能核实，已隐藏跨部门回复。' }}</p>
                  <ReplyContent v-else :text="taskFor(m)?.message || m.text" />
                    <WebSources :sources="taskFor(m)?.web_sources ?? m.web_sources" />
                    <TaskExtras v-if="taskFor(m)" :task="taskFor(m)" />
                    <div v-if="visibleLinks(m).length" class="links message-links"><button v-for="l in visibleLinks(m)" :key="l.path" type="button" @click="navigate(l.path)">{{ l.label }} →</button></div>
                    <div v-if="m.providers?.length > 1" class="links"><button v-for="k in m.providers" :key="k" type="button" :disabled="busy" @click="selectProvider(k)">{{ connectorName(k) }}</button></div>
                    <ReplyTools v-if="!m.shared_read_only && !taskFor(m)?.shared_read_only" :message="m" :last="i === messages.length - 1" @focus-input="focusInput" />
                  </div>
                </article>
              </template>

              <!-- 正在进行的一轮 -->
              <article v-if="liveTurn" class="turn ai" aria-label="小聚正在回复" :aria-busy="true">
                <div class="ai-body">
                  <div class="reply-hd"><XiaojuMark :size="20" /><b>小聚</b></div>
                  <ProcessBlock v-if="execution" :task="execution" :live="executing" :poll-error="pollError" :labels="STATE_LABELS">
                    <ThinkingBlock v-if="execution.partial_thinking" :thinking="execution.partial_thinking" :active="executing && !execution.partial_text" />
                    <TaskExtras :task="x.visibleTask(execution)" part="outcomes" />
                  </ProcessBlock>
                  <ReplyContent v-if="execution?.partial_text" :text="execution.partial_text" streaming />
                  <div v-else-if="chatting && !execution" class="typing" role="status" aria-label="正在思考"><i /></div>
                  <WebSources :sources="execution?.web_sources" />
                  <TaskExtras v-if="execution" :task="x.visibleTask(execution)" />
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

                <template v-else-if="active.key === 'anarlog'">
                  <div class="scope-note">Anarlog 通过本机 CLI/MCP 接入。正式服务器不会读取员工电脑里的会议库。</div>
                  <ol class="setup-steps">
                    <li>在本机 Anarlog 桌面端安装 CLI &amp; MCP。</li>
                    <li>启动本机小聚，并确认 `anarlog --json doctor` 可运行。</li>
                    <li>在对话中说“检查我的 Anarlog 本地连接”或直接查找会议。</li>
                  </ol>
                  <div class="connection-result" :class="active.state === 'ready' ? 'success' : 'failure'" role="status">
                    <b>{{ active.state_label }}</b>
                    <p>会议读取、转写分页和行动项都只走本机数据。摘要修改只暂存提案，必须回到 Anarlog 桌面端审核。</p>
                  </div>
                  <el-button type="primary" @click="input = '检查我的 Anarlog 本地连接'; manualMode = false; focusInput()">检查本地连接</el-button>
                </template>
                <template v-else>
                  <div v-if="!active.can_configure" class="scope-note">你可以查看说明。企业级凭证配置与连接检测，请由平台管理员登录后完成。</div>
                  <template v-else>
                    <div v-if="active.key === 'lemoncloud'" class="scope-note">当前支持验证柠檬云财税开放平台的应用基础授权。账套授权及现有财务同步接口还需联调，凭证文件导入可继续使用。</div>
                    <div v-else class="callback-info"><span class="section-label">接收消息回调地址</span><code>{{ catalog.callback_url }}</code><el-button size="small" @click="copy(catalog.callback_url)">复制地址</el-button><p v-if="localAddress" class="jc-small jc-muted">当前使用本机地址。正式回调前，需要将服务器 PUBLIC_BASE_URL 配置为企业微信可访问的 HTTPS 域名。</p></div>
                    <el-form label-position="top" :disabled="busy" @submit.prevent>
                      <el-form-item v-for="field in active.fields" :key="field.key" :label="field.label" :for="`assistant-${field.key}`">
                        <el-input :id="`assistant-${field.key}`" v-model="form[field.key]" :aria-label="field.label" :type="field.secret ? 'password' : 'text'" :show-password="field.secret" :maxlength="512" :placeholder="importedCredentials?.fields.includes(field.key) ? '已从文件读取' : field.configured ? '已配置，留空沿用' : field.hint" autocomplete="off" />
                        <div class="field-hint">{{ field.hint }}<span v-if="field.configured"> · 服务器已配置</span></div>
                      </el-form-item>
                    </el-form>
                    <div v-if="active.key === 'wecom'" class="callback-actions"><el-button size="small" :disabled="busy" @click="generateCallback">生成新的回调密钥</el-button><el-button v-if="form.wecom_callback_token && form.wecom_callback_aes_key" size="small" @click="copyCallback">复制回调配置</el-button><p class="jc-small jc-muted">回调 Token 和 EncodingAESKey 需与企业微信后台保持一致。</p></div>
                    <p class="credential-note">{{ importedCredentials ? '已读取接入文件。检测和保存时会使用本次导入值，手动填写会覆盖对应字段。' : '留空时沿用服务器已有值，回调密钥可自动生成。' }}</p>
                    <div class="setup-actions"><el-button :disabled="busy" @click="chooseCredentialFile(active.key)">导入接入文件</el-button><el-button :loading="testing" :disabled="busy && !testing" @click="configure(false)">只检测</el-button><el-button type="primary" :loading="saving" :disabled="busy && !saving" @click="configure(true)">{{ active.key === 'wecom' ? '验证并启用' : '验证并保存' }}</el-button></div>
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

          <footer v-if="!opening && !restoring && (messages.length || chatting || execution)" class="dock">
            <div class="col">
              <Composer ref="composer" v-model="input" v-model:selected-model="selectedModel" v-model:thinking="selectedThinking"
                :attachments="attachments" :models="catalog.runtime?.models || []" :model-catalog="catalog.runtime?.model_catalog || []"
                :disabled="composerBusy" :executing="executing" :uploading="uploading" :can-attach="!!(automaticMode || rosterOnly) && !busy && !x.restricted.value"
                @send="send" @stop="cancelExecution" @attach="businessInput?.click()"
                @files="uploadFiles" @remove="removeAttachment" @options="saveConversationOptions" />
              <p class="foot">按当前账号权限查询 · 重要操作由你确认</p>
            </div>
          </footer>
        </div>

        <PreviewPane v-if="panelOpen" @focus-input="focusInput" />
      </div>
    </main>

    <input ref="credentialInput" type="file" accept=".env,.json,.txt" hidden @change="importCredentialFile" />
    <input ref="businessInput" type="file" accept=".xlsx,.xls,.csv,.tsv,.doc,.docx,.ppt,.pptx,.pdf,.txt,.md,.png,.jpg,.jpeg,.webp,.gif" multiple hidden @change="uploadBusinessFiles" />
    <BusinessMenu v-model="businessMenu" :from="backTo" :access="catalog.access" @pick="fillBusinessPrompt" />
    <WikiGraphDialog v-model="wikiGraphOpen" @ask-xiaoju="askFromWiki" />
    <MemoryDrawer v-model="memoryDrawerOpen" v-model:enabled="useMemory" />
    <WikiCompileDialog :target="wikiCompileTarget" @close="x.openWikiCompile(null)" @confirm-submit="submitWikiCompile" />

  </div>
</template>

<script setup>
import KnowledgeShare from '@/components/KnowledgeShare.vue'
import { Connection } from '@element-plus/icons-vue'
import WecomImport from '@/components/WecomImport.vue'
import { verifiedConnection, connectionState } from '@/composables/useWecomAuthorization'
import { deleteRecord } from '@/composables/useRecordDeletion'
import { computed, nextTick, onBeforeUnmount, onMounted, provide, reactive, ref, toRefs, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { DataAnalysis, FolderOpened, Grid, MagicStick, Share, TopRight } from '@element-plus/icons-vue'
import { uploadFile } from '@/composables/useXiaojuFiles'
import PreviewPane from './xiaoju/PreviewPane.vue'
import ReplyTools from './xiaoju/ReplyTools.vue'
import FileCards from './xiaoju/FileCards.vue'
import PersonaBar from '@/components/xiaoju/PersonaBar.vue'
import WikiGraphDialog from '@/components/xiaoju/WikiGraphDialog.vue'
import MemoryDrawer from '@/components/xiaoju/MemoryDrawer.vue'
import WikiCompileDialog from '@/components/xiaoju/WikiCompileDialog.vue'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { useXiaoju } from '@/composables/useXiaoju'
import Organizer from '@/components/organizer/Organizer.vue'
import Composer from './xiaoju/Composer.vue'
import ProcessBlock from './xiaoju/ProcessBlock.vue'
import ThinkingBlock from './xiaoju/ThinkingBlock.vue'
import WebSources from './xiaoju/WebSources.vue'
import TaskExtras from './xiaoju/TaskExtras.vue'
import XiaojuMark from './xiaoju/XiaojuMark.vue'
import ReplyContent from './xiaoju/ReplyContent.vue'
import BusinessMenu from './xiaoju/BusinessMenu.vue'
import IndependentActions from './xiaoju/IndependentActions.vue'
import { canOpenPage, officeSubject, quickActions } from './xiaoju/quickActions'

const organizer = ref()
const route = useRoute()
const router = useRouter()
const auth = useAuth()
const x = useXiaoju()
provide('xiaoju', reactive(x))
const {
  catalog, loadError, chatting, executing, execution, pollError, manualMode, uploading, attachments, businessInput,
  credentialInput, panelOpen, restoring, sessionFiles, sessionArtifacts, automaticMode, rosterOnly, STATE_LABELS, busy, input, messages, conversations, sessionId,
  selectedModel, selectedThinking, useMemory, selectedPersonaId, selectedPersona, wikiCompileTarget, composerBusy, active, form, result, workConfig, workTest, scrollArea, localAddress,
  testing, saving, working, importedCredentials,
} = toRefs(reactive(x))
const { unbindCli, scrollDown, connectorName, loadCatalog, selectProvider, ask, newConversation,
  loadConversation, forkConversation, saveConversationOptions, taskFor, cancelExecution, uploadFiles,
  removeAttachment, uploadBusinessFiles, importCredentialFile, navigate, copy, downloadConfig, prepareWorkbuddy, generateCallback,
  copyCallback, configure, init, dispose, refreshConversations, openConnector, chooseCredentialFile } = x

const composer = ref()
const shareTrigger = ref()
const businessMenu = ref(false)
const wikiGraphOpen = ref(false)
const memoryDrawerOpen = ref(false)
function onToolCmd(cmd) {
  if (cmd === 'memory') memoryDrawerOpen.value = true
  else if (cmd === 'wiki') wikiGraphOpen.value = true
  else if (cmd === 'organize') organizer.value?.open()
  else if (cmd === 'share') shareTrigger.value?.click()
}
const pinging = ref(false)
const pingState = ref(null)
const keyword = ref('')
const sideOpen = ref(false)
const sideCollapsed = ref(localStorage.getItem('xj_side') === '0')
const atBottom = ref(true)
const isMac = /Mac|iPhone|iPad/.test(navigator.platform)
const visibleLinks = m => (x.readable.value ? taskFor(m)?.links || m.links || [] : []).filter(link => canOpenPage(auth, router, link.path))
const backTo = computed(() => {
  if (canOpenPage(auth, router, route.query.from)) return route.query.from
  if (auth.hasMenu('portal')) return '/'
  return catalog.value.access?.pages?.find(page => canOpenPage(auth, router, page.path))?.path || '/account'
})
const firstName = computed(() => auth.profile?.name || '同事')
const greeting = computed(() => { const h = new Date().getHours(); return h < 11 ? '早上好' : h < 14 ? '中午好' : h < 18 ? '下午好' : '晚上好' })
const currentTitle = computed(() => conversations.value.find((c) => c.id === sessionId.value)?.title || (messages.value.length ? '对话' : '新对话'))

const personalStatus = computed(() => ({
  unbound: '绑定我的企业微信', expired: '授权已过期', identity_mismatch: '企业或员工不一致',
  password_required: '请先修改密码', identity_unverified: '身份未核实', unavailable: '连接暂不可用',
})[connectionState(catalog.value.wecom_cli)])
const connectorCards = computed(() => (catalog.value.connectors || []).map(item => {
  if (item.key !== 'wecom' || !/个人连接|CLI/.test(item.state_label || '') || verifiedConnection(catalog.value.wecom_cli)) return item
  return { ...item, state: 'unverified', state_label: '个人连接待核验' }
}))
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
    const model = selectedModel.value || null
    const res = await api.post('/assistant/ping', { model }, { silent: true })
    if (model !== (selectedModel.value || null)) return
    pingState.value = res
    if (res.reachable) ElMessage.success(`${shortModelName(res.model)} 连通正常（${res.latency_ms}ms）`)
    else ElMessage.warning(`模型暂未连通：${res.error || '请检查网关或账号状态'}`)
  } catch (err) {
    ElMessage.warning(err.message || '模型探活失败')
  } finally {
    pinging.value = false
  }
}

const attentionOnly = ref(false)
const attentionCount = computed(() => conversations.value.filter(c => c.pending).length)
watch(attentionCount, count => { if (!count) attentionOnly.value = false })
const groups = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  const now = new Date(); const day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000
  const buckets = [['今天', day0], ['昨天', day0 - 86400], ['近 7 天', day0 - 6 * 86400], ['更早', -Infinity]]
  const out = buckets.map(([label]) => ({ label, items: [] }))
  for (const c of conversations.value) {
    if (attentionOnly.value && !c.pending) continue
    if (kw && !(c.title || '').toLowerCase().includes(kw)) continue
    const t = c.updated_at || c.created_at || 0
    out[buckets.findIndex(([, start]) => t >= start)].items.push(c)
  }
  return out.filter((g) => g.items.length)
})

const suggestions = computed(() => quickActions(auth, catalog.value, backTo.value))
function chooseSuggestion(item) {
  if (item.upload) businessInput.value?.click()
  else fillBusinessPrompt(item.text, !item.personal)
}
function focusInput() { nextTick(() => composer.value?.focus()) }

const liveTurn = computed(() => (chatting.value || executing.value || execution.value) &&
  !(execution.value && messages.value.some((m) => m.role === 'assistant' && m.task_id === execution.value.id)) &&
  messages.value[messages.value.length - 1]?.role === 'user')

function send() { ask(); nextTick(() => composer.value?.focus()) }
function askShared(prompt) {
  if (busy.value || !auth.hasMenu('kb') || input.value.trim() || attachments.value.length || x.reference.value) return
  startNew()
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
  nextTick(() => composer.value?.focus())
}
function onSelectPersona(persona) {
  selectedPersona.value = persona || null
  if (!persona) {
    ElMessage.info('已恢复小聚默认综合助手模式')
    return
  }
  if (persona.thinking && ['off', 'medium', 'high'].includes(persona.thinking)) {
    selectedThinking.value = persona.thinking
  }
  if (!x.restricted.value) {
    if (typeof persona.business_enabled === 'boolean') x.businessEnabled.value = persona.business_enabled
    if (typeof persona.web_search === 'boolean') x.webSearch.value = persona.web_search
  }
  ElMessage.success(`已切换为「${persona.name}」`)
}
function pickPersonaExample(prompt, persona) {
  if (persona) onSelectPersona(persona)
  input.value = prompt
  focusInput()
}
function askFromWiki(prompt) {
  if (composerBusy.value) return
  x.webSearch.value = false
  x.businessEnabled.value = true
  input.value = prompt
  focusInput()
}
function submitWikiCompile(payload) {
  if (!payload?.prompt) return
  x.webSearch.value = false
  x.businessEnabled.value = true
  ask(payload.prompt, false, 'prompt', true)
}
function startNew() {
  if (composerBusy.value) return
  composer.value?.cancelVoice()
  newConversation()
  sideOpen.value = false
  if (route.params.id) router.push({ name: 'xiaoju', query: route.query.from ? { from: route.query.from } : {} })
  nextTick(() => composer.value?.focus())
}
function openConv(id) {
  if (id !== sessionId.value) composer.value?.cancelVoice()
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
const openSide = () => { if (window.innerWidth <= 900) sideOpen.value = true; else toggleSide() }
function onScroll() {
  const el = scrollArea.value
  if (el) atBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

watch(selectedModel, () => { pingState.value = null })
watch(sessionId, (id) => {
  if (id && route.params.id !== id) router.replace({ name: 'xiaoju', params: { id }, query: route.query.from ? { from: route.query.from } : {} })
})
watch(() => route.params.id, (id) => {
  if (id && id !== sessionId.value && !composerBusy.value) loadConversation(String(id))
  else if (!id && sessionId.value && !composerBusy.value) newConversation()
})
watch(() => messages.value.length, (n) => { if (!n) atBottom.value = true; else if (atBottom.value) scrollDown() })
watch(() => [execution.value?.partial_text, execution.value?.partial_thinking, execution.value?.artifacts?.length], () => { if (atBottom.value) scrollDown() })

function onKey(e) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); startNew() }
  else if (e.key === '/' && !panelOpen.value && !['INPUT', 'TEXTAREA'].includes(document.activeElement?.tagName)) { e.preventDefault(); composer.value?.focus() }
}
// 首次恢复历史或抽屉草稿期间，不显示会被初始化覆盖的新会话输入框。
const opening = ref(Boolean(route.params.id || useAssistant().draftTransfer || useAssistant().initialDraft))
onMounted(async () => {
  window.addEventListener('keydown', onKey)
  try { await init(route.params.id ? String(route.params.id) : '') }
  finally { opening.value = false }
  if (messages.value.length) scrollDown()
  nextTick(() => composer.value?.focus())
})
onBeforeUnmount(() => { window.removeEventListener('keydown', onKey); dispose() })
watch(() => auth.profile?.id, (id, old) => { if (old && id !== old) { dispose(); router.replace({ name: 'xiaoju' }); refreshConversations() } })
</script>

<style scoped>
.resume-note { font-size: 12px; text-align: center; color: var(--jc-ink-3); margin: 10px 0 20px; }
.xj { --side-w: 246px; --jc-ink: #1c2536; --jc-ink-2: #455165; --jc-ink-3: #697586; --jc-line: #dfe3ea; --jc-line-2: #eaedf2; --jc-surface-2: #f4f6f9; display: flex; height: 100vh; height: 100dvh; overflow: hidden; background: #fff; color: var(--jc-ink); -webkit-font-smoothing: antialiased; }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; border: 0; }
.xj :focus-visible:not(input):not(textarea) { outline: 2px solid var(--jc-brand); outline-offset: 3px; }
/* ---------- 侧栏 ---------- */
.side { width: var(--side-w); flex-shrink: 0; display: flex; flex-direction: column; gap: 6px; padding: 12px 10px; background: #f6f7f9; border-right: 1px solid var(--jc-line-2); transition: width .2s, padding .2s, opacity .2s; overflow: hidden; }
.side-collapsed .side { width: 0; padding-left: 0; padding-right: 0; opacity: 0; border-right: 0; }
.side-hd { display: flex; align-items: center; justify-content: space-between; padding: 2px 4px 8px; }
.brand { display: flex; align-items: center; gap: 8px; border: 0; background: transparent; color: var(--jc-ink); font: inherit; cursor: pointer; padding: 4px; border-radius: 8px; }
.brand b { font-size: 17px; font-weight: 600; letter-spacing: .2px; }
.brand-tag { padding: 1px 6px; border-radius: 999px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 10.5px; font-weight: 600; }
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
.conv.on { background: #e5eaf3; }
.ct { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; padding: 7px 10px; border: 0; background: transparent; color: var(--jc-ink-2); font: inherit; font-size: 13px; text-align: left; cursor: pointer; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.ct > span { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ct small,.attention b { flex: none; font-size: 11px; color: #805314; border-radius: 6px; padding: 2px 5px; background: #fff0d4; }
.attention { display: flex; align-items: center; justify-content: space-between; font: inherit; font-size: 13px; color: var(--jc-brand); background: none; padding: 7px 10px; border: 0; border-radius: 8px; cursor: pointer; }
.attention:hover,.attention[aria-pressed=true] { background: #e7ecf6; }
.conv.on .ct { color: var(--jc-ink); font-weight: 500; }
.ct > .conversation-dot { flex-shrink: 0; width: 6px; height: 6px; border-radius: 50%; background: var(--jc-brand); animation: pulse 1.2s infinite; }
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
.back, .side-link { display: flex; align-items: center; gap: 6px; padding: 8px 10px; border: 0; border-radius: 8px; background: transparent; color: var(--jc-ink-3); font: inherit; font-size: 12px; cursor: pointer; text-align: left; }
.side-link { color: var(--jc-ink-2); }
.back:hover, .side-link:hover { background: rgba(20, 24, 40, .055); color: var(--jc-brand); }
.mem-dot { width: 7px; height: 7px; border-radius: 50%; background: #aeb7c6; flex-shrink: 0; }
.mem-dot.on { background: var(--jc-up); box-shadow: 0 0 0 2px rgba(47, 107, 79, .18); }
.tool-badge { font-size: 11px; color: #9d551d; font-weight: 600; }
.dd-row { display: inline-flex; align-items: center; gap: 7px; min-width: 170px; }
.dd-sub { margin-left: auto; font-size: 11px; color: var(--jc-ink-3); }
.dd-sub.warn { color: #9d551d; font-weight: 600; }
.scrim { display: none; }

/* ---------- 主区 ---------- */
.main { position: relative; flex: 1; min-width: 0; display: flex; flex-direction: column; }
.top { display: flex; align-items: center; gap: 8px; height: 58px; padding: 0 20px; flex-shrink: 0; border-bottom: 1px solid var(--jc-line-2); background: rgba(255, 255, 255, .94); }
.menu { display: none; }
.side-collapsed .menu { display: grid; }
.title { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; font-size: 14px; font-weight: 500; color: var(--jc-ink-2); }
.model-pill,.bar-action { display: inline-flex; align-items: center; gap: 6px; height: 33px; padding: 0 10px; border: 1px solid transparent; border-radius: 9px; background: transparent; color: var(--jc-ink-2); font: inherit; font-size: 13px; cursor: pointer; white-space: nowrap; }
.bar-action .el-icon { font-size: 16px; }
.bar-action .count-badge { color: var(--jc-brand); font-weight: 600; }
.bar-action:hover,.bar-action[aria-pressed=true],.model-pill:hover { background: #eef2f8; color: var(--jc-brand); }
.model-pill { font-size: 12px; color: var(--jc-ink-3); }
.model-pill i { height: 6px; width: 6px; border-radius: 50%; background: #96a5be; }
.model-pill i.verified { background: var(--jc-up); }
.model-pill i.err { background: var(--jc-down); }
.stage-center { container-name: chat; container-type: inline-size; }
.stage { position: relative; flex: 1; min-height: 0; display: flex; }
.stage-center { position: relative; flex: 1; min-width: 0; display: flex; flex-direction: column; }
.scroll { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; overflow-anchor: auto; }
.col { width: 100%; max-width: 880px; margin: 0 auto; padding: 0 32px; }
.scroll .col { padding-top: 18px; padding-bottom: 44px; }
.dock { flex-shrink: 0; padding: 8px 0 max(12px, env(safe-area-inset-bottom)); background: #fff; }
.foot { margin: 9px 0 0; color: var(--jc-ink-3); font-size: 11px; line-height: 1.5; text-align: center; }
.to-bottom { position: absolute; left: 50%; bottom: 128px; transform: translateX(-50%); display: grid; place-items: center; width: 34px; height: 34px; border: 1px solid var(--jc-line); border-radius: 50%; background: var(--jc-surface); color: var(--jc-ink-2); box-shadow: 0 4px 14px rgba(20, 24, 40, .1); cursor: pointer; z-index: 2; }

/* ---------- 空对话 ---------- */
.hero { display: flex; flex-direction: column; align-items: stretch; min-height: calc(100dvh - 130px); justify-content: center; padding: 24px 0 6vh; max-width: 750px; margin: auto; }
.hello { display: flex; align-items: center; gap: 12px; }
.hero-mark { color: var(--jc-brand); display: flex; }
.hero h1 { margin: 0; color: var(--jc-ink); font-size: clamp(24px, 3.2vw, 32px); line-height: 1.35; font-weight: 600; letter-spacing: -1px; }
.hero > p { margin: 9px 0 25px 4px; color: var(--jc-ink-3); font-size: 17px; line-height: 1.7; }
.hero :deep(.composer) { width: 100%; padding: 20px 16px 14px 20px; border-radius: 21px; box-shadow: 0 6px 22px #203a6a0a, 0 2px 4px #203a6a05; }
.hero :deep(.composer:focus-within) { border-color: #a7b8dc; }
.hero :deep(.composer textarea) { min-height: 70px; font-size: 16px; }
.cards { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; width: 100%; margin-top: 23px; }
.card { display: grid; grid-template-columns: auto minmax(0,1fr) auto; grid-template-rows: auto auto; column-gap: 12px; row-gap: 5px; align-items: center; padding: 15px; border: 1px solid var(--jc-line-2); border-radius: 13px; background: #fff; color: var(--jc-ink); font: inherit; text-align: left; cursor: pointer; transition: border-color .15s, background .15s; }
.card:hover:not(:disabled) { border-color: #bdcbe6; background: #fafbfe; }
.card:disabled { opacity: .55; cursor: not-allowed; }
.ci { grid-row: span 2; display: grid; place-items: center; width: 38px; height: 38px; border-radius: 11px; background: #edf2fb; color: var(--jc-brand); }
.card b { font-size: 14px; font-weight: 550; }
.card-arrow { grid-column: 3; grid-row: 1 / 3; color: #9ba7b9; }
.card:hover .card-arrow { color: var(--jc-brand); }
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
.turn.user { flex-direction: column; align-items: flex-end; margin: 8px 0 26px; }
.bubble { max-width: min(620px, 85%); padding: 11px 18px; border-radius: 22px 22px 6px 22px; background: #eef2f8; color: var(--jc-ink); font-size: 15.5px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; }
.reply-hd { display: flex; align-items: center; gap: 7px; margin: 0 0 14px; color: var(--jc-brand); font-size: 14px; }
.turn.ai { align-items: flex-start; }
.ai-body { flex: 1; min-width: 0; }
.typing { display: flex; padding: 12px 0; }
.typing i { width: 9px; height: 9px; border-radius: 50%; background: var(--jc-brand); animation: pulse 1.2s infinite ease-in-out; }
@keyframes pulse { 50% { opacity: .35; } }
.links { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.links button { padding: 6px 12px; border: 1px solid var(--jc-line); border-radius: 999px; background: var(--jc-surface); color: var(--jc-ink-2); font: inherit; font-size: 12px; cursor: pointer; }
.links button:hover:not(:disabled) { border-color: var(--jc-brand); color: var(--jc-brand); }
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

/* ---------- 手机 / 窄屏 ---------- */
@container chat (max-width: 635px) {
  .cards { grid-template-columns: 1fr; gap: 6px; margin-top: 14px; }
  .card { padding: 10px 12px; }
  .col { padding-left: 17px; padding-right: 17px; }
  .hero { padding-bottom: 16px; }
  .hero > p { font-size: 15px; margin-bottom: 16px; }
  .hero :deep(.composer) { padding: 14px 11px; }
  .hero :deep(.composer textarea) { min-height: 50px; }
  .conn { margin-top: 15px; }
}
@media (max-width: 900px) {
  .side { position: fixed; z-index: 30; top: 0; bottom: 0; left: 0; width: 280px; padding: 12px 10px; opacity: 1; transform: translateX(-100%); transition: transform .22s ease; box-shadow: 0 0 40px rgba(20, 24, 40, .18); border-right: 0; }
  .side-collapsed .side { width: 280px; padding: 12px 10px; opacity: 1; }
  .side-open .side { transform: none; }
  .side-open .scrim { display: block; position: fixed; inset: 0; z-index: 25; background: rgba(20, 24, 40, .3); }
  .menu { display: grid; }
  .col { padding: 0 20px; }
  .cards { grid-template-columns: 1fr; }
  .hero h1 { font-size: 24px; }
  .bubble { font-size: 15px; }
  .model-pill { display: none; }
  .setup-card, .manual { margin-left: 0; }
  .to-bottom { bottom: 118px; }
}
@media (max-width: 640px) { .top { height: 52px; padding: 0 8px; gap: 2px; } .bar-action { font-size: 12px; padding-inline: 6px; } .col { padding: 0 16px; } .scroll .col { padding-top: 8px; } .turn { margin-bottom: 28px; } .foot { font-size: 10px; } }
@media (hover: none) { .more { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .scroll { scroll-behavior: auto; } .side { transition: none; } .typing i, .ct > .conversation-dot { animation: none; } }
.organize { position:relative; flex:none; }
.organize b { font-size:11px; color:#9d551d; }
@media(max-width:1060px) {
  .organize span { display:none; }
  .organize b { position:absolute; top:-4px; right:0; font-size:10px; }
}
.shared-text { white-space:pre-wrap; line-height:1.8; overflow-wrap:anywhere; margin:0; }
.share-entry { flex:none; }
@media(max-width:1060px) { .share-entry { color:var(--jc-brand); } .share-entry .el-icon { display:none; } }
@media(max-width:480px) { .bar-action.ready .el-icon { display:none; } .top .bar-action { padding-inline:4px; gap:3px; } }
@media(max-width:360px) { .top .title { display:none; } .top { justify-content:space-between; } }
</style>
<style>
.xj-dd-row { display: inline-flex; align-items: center; gap: 7px; min-width: 176px; }
.xj-dd-dot { width: 7px; height: 7px; border-radius: 50%; background: #aeb7c6; flex-shrink: 0; }
.xj-dd-dot.on { background: var(--jc-up, #2f6b4f); box-shadow: 0 0 0 2px rgba(47, 107, 79, .18); }
.xj-dd-sub { margin-left: auto; font-size: 11px; color: var(--jc-ink-3, #697586); }
.xj-dd-sub.warn { color: #9d551d; font-weight: 600; }
</style>
