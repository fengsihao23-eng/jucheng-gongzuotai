<template>
  <slot :open="open" />
  <el-drawer :model-value="opened" :with-header="false" size="min(588px, 100vw)" append-to-body destroy-on-close
    class="knowledge-share" title="跨部门资料" :close-on-click-modal="false" :close-on-press-escape="!saving"
    @update:model-value="value => !value && close()">
    <section class="sharing" aria-label="跨部门资料" data-audit-private>
      <header>
        <i><el-icon><Connection /></el-icon></i>
        <div><h2>跨部门资料</h2><small>{{ auth.profile?.dept_name || '知识库' }}</small></div>
        <button type="button" aria-label="刷新跨部门申请" class="icon" :disabled="busy" @click="refresh()"><el-icon><Refresh /></el-icon></button>
        <button type="button" aria-label="关闭跨部门资料" class="icon" :disabled="saving" @click="close"><el-icon><Close /></el-icon></button>
      </header>
      <nav v-if="!reading">
        <button v-for="[key,label] in tabs" :key="key" type="button" :aria-pressed="tab === key" :disabled="busy" @click="changeTab(key)">
          {{ label }}<span v-if="key === 'inbox' && pending">{{ pending }}</span>
        </button>
      </nav>
      <div class="scroll" ref="scroll">
        <p v-if="message" class="ok" role="status">{{ message }}</p>
        <p v-if="error" class="warning" role="alert">{{ error }}</p>
        <el-skeleton v-if="loading" animated :rows="5" />
        <div v-else-if="!loaded" class="empty">
          <p>暂时无法读取申请清单。</p>
          <el-button plain @click="refresh()">重新获取</el-button>
        </div>
        <article v-else-if="reading" class="reader">
          <button type="button" class="link" @click="leaveReader">← 返回申请</button>
          <h3>{{ reading.title }}</h3>
          <div class="meta">只读 · {{ reading.version }} · {{ datetime(reading.expires_at) }} 到期</div>
          <div class="prose">{{ reading.content_text }}</div>
        </article>
        <template v-else-if="tab === 'create'">
          <form id="kb-sharing-request" @submit.prevent="create">
            <p class="lead">说明需要的资料，由对方选择可提供的文档。</p>
            <label>接收部门</label>
            <el-select v-model="form.department_code" filterable :disabled="saving" placeholder="选择部门" aria-label="接收部门"
                       @change="form.recipient_id = null">
              <el-option v-for="d in departments" :key="d.code" :value="d.code" :label="d.name" />
            </el-select>
            <p v-if="!departments.length" class="warning">暂无可接收申请的其他部门。</p>
            <label>接收同事 <small>选填</small></label>
            <el-select v-model="form.recipient_id" filterable clearable :disabled="saving || !form.department_code" placeholder="自动选择一位同事" aria-label="接收同事">
              <el-option v-for="person in contacts" :key="person.id" :value="person.id" :label="person.name" />
            </el-select>
            <label for="share-topic">需要的资料</label>
            <input id="share-topic" maxlength="120" v-model.trim="form.topic" :disabled="saving" placeholder="例如，校园项目投标方案模板" />
            <label for="share-reason">使用目的</label>
            <textarea id="share-reason" rows="4" maxlength="300" v-model.trim="form.purpose" :disabled="saving" placeholder="说明用于哪项工作，需要参考哪些内容" />
            <label v-if="auth.canUseXiaoju" class="option">
              <input type="checkbox" v-model="form.assistant" :disabled="saving" />
              <span>同时申请让小聚查阅<small>获准后，小聚可在你的对话中引用这几份资料。</small></span>
            </label>
            <p class="meta">申请内容仅发送给接收人。授权只限指定文档，到期自动失效。</p>
          </form>
        </template>
        <section v-else-if="active">
          <button type="button" class="link" :disabled="busy" @click="select(null)">← 返回清单</button>
          <div class="request">
            <div class="between"><span>{{ party(active) }}</span><span class="badge" :class="active.state">{{ status(active) }}</span></div>
            <h3>{{ active.topic }}</h3>
            <p>{{ active.purpose }}</p>
            <small>{{ datetime(active.created_at) }} 提交 · {{ active.assistant ? '本人及小聚只读' : '仅本人阅读' }}</small>
            <small v-if="active.reviewer_name">处理人 {{ active.reviewer_name }}</small>
            <small v-if="active.expires_at">{{ datetime(active.expires_at) }} 到期</small>
            <p v-if="active.note" class="reply">处理意见　{{ active.note }}</p>
          </div>
          <ShareDecision v-if="tab === 'inbox' && active.state === 'pending' && active.can_review" :key="identity(active)"
                         :request="active" :disabled="busy" @decide="decide" @denied="blocked" />
          <template v-else-if="active.state === 'approved'">
            <div v-if="tab === 'mine' && readable(active)" class="approved-docs">
              <h4>获准查阅的资料</h4>
              <div v-for="doc in active.documents" :key="doc.id" class="document">
                <div><b>{{ doc.title }}</b><small>{{ doc.version }} · 只读</small></div>
                <button type="button" class="link" :disabled="busy" @click="read(doc.id)">阅读</button>
                <button v-if="active.assistant && auth.canUseXiaoju" type="button" class="link" :disabled="busy || askDisabled" @click="ask(doc.id)">问小聚</button>
              </div>
              <p class="meta" v-if="active.assistant">{{ askDisabled ? '当前对话仍有任务或草稿，请稍后再试。' : '问小聚会打开新对话，问题可修改，确认发送后才查阅。' }}</p>
            </div>
            <p v-else-if="tab === 'mine'" class="warning">授权已不可用，请重新申请。</p>
          </template>
          <p v-else-if="tab === 'mine' && active.state === 'pending'" class="meta">等待对方选择资料并授权。处理后你会收到通知。</p>
          <div v-if="active.can_revoke || active.can_cancel" class="minor-action">
            <template v-if="confirming">
              <p>{{ active.can_revoke ? '撤销后，申请人和小聚将不能继续读取本次授权的资料。' : '撤回后，对方将无法再处理本次申请。' }}</p>
              <el-button :disabled="busy" @click="confirming = false">返回</el-button>
              <el-button type="danger" plain :loading="saving" @click="decide({action:active.can_revoke ? 'revoke' : 'cancel'})">
                {{ active.can_revoke ? '确认撤销授权' : '确认撤回申请' }}
              </el-button>
            </template>
            <el-button v-else plain :disabled="busy" @click="confirming = true">{{ active.can_revoke ? '撤销授权' : '撤回申请' }}</el-button>
          </div>
        </section>
        <section v-else>
          <div class="empty" v-if="!entries.length">
            <el-icon><Document /></el-icon>
            <p>{{ tab === 'mine' ? '暂时没有发出的申请' : '暂时没有收到申请' }}</p>
          </div>
          <button type="button" v-for="r in entries" :key="r.id" class="item" @click="select(r)">
            <span class="between"><b>{{ r.topic }}</b><span class="badge" :class="r.state">{{ status(r) }}</span></span>
            <small>{{ party(r) }} · {{ datetime(r.created_at) }}</small>
          </button>
        </section>
      </div>
      <footer v-if="tab === 'create' && loaded && !loading">
        <el-button :disabled="saving" @click="close">取消</el-button>
        <el-button type="primary" :disabled="!validForm" :loading="saving" @click="create">发送申请</el-button>
      </footer>
      <footer v-if="reading && active?.assistant && auth.canUseXiaoju">
        <el-button type="primary" :disabled="busy || askDisabled" @click="ask(reading.id)">在新对话中问小聚</el-button>
      </footer>
    </section>
  </el-drawer>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Close, Connection, Document, Refresh } from '@element-plus/icons-vue'
import { useRouter, useRoute } from 'vue-router'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'
import { useAssistant } from '@/store/assistant'
import { datetime } from '@/utils/format'
import ShareDecision from './ShareDecision.vue'

const props = defineProps({ fromChat:Boolean, askDisabled:Boolean })
const emit = defineEmits(['ask'])
const auth = useAuth(), router = useRouter(), route = useRoute()
const tabs = [['create','发起申请'], ['mine','我的申请'], ['inbox','我收到的']]
const names = {pending:'待处理', approved:'已授权', cancelled:'已撤回', revoked:'已撤销', rejected:'未通过', expired:'已到期', invalid:'已失效'}
const endpoint = '/kb/sharing'
const opened = ref(false), tab = ref('create'), loading = ref(false), saving = ref(false), loaded = ref(false)
const error = ref(''), message = ref(''), confirming = ref(false), scroll = ref()
const departments = ref([]), mine = ref([]), inbox = ref([]), selected = ref(null), reading = ref(null)
const active = computed(() => entries.value.find(row => row.id === selected.value))
const entries = computed(() => tab.value === 'mine' ? mine.value : inbox.value)
const pending = computed(() => inbox.value.filter(r => r.can_review && r.state === 'pending').length)
const form = reactive({})
const contacts = computed(() => departments.value.find(d => d.code === form.department_code)?.contacts || [])
const busy = computed(() => loading.value || saving.value)
const validForm = computed(() => form.topic?.trim() && form.purpose?.trim() && departments.value.some(d => d.code === form.department_code) &&
  (!form.recipient_id || contacts.value.some(person => person.id === form.recipient_id)))
const identity = r => r.id + ':' + r.version
const party = r => tab.value === 'mine' ? [r.department_name,r.recipient_name].filter(Boolean).join(' · ') :
  [r.requester_department,r.requester_name].filter(Boolean).join(' · ')
const status = r => names[r.state] || '待核对'
const readable = r => r?.state === 'approved' && r.can_read && Date.parse(r.expires_at) > Date.now()
const resetForm = () => Object.assign(form,{department_code:'',recipient_id:null,topic:'',purpose:'',assistant:props.fromChat})
let owner, epoch, permission, current, readingTimer
function valid(signal) {
  return opened.value && current?.signal === signal && !signal.aborted && !sessionChanged() && auth.hasMenu('kb') &&
    owner === auth.profile?.id && epoch === auth.sessionEpoch && permission === auth.profile?.permission_revision
}
function interrupt() {
  current?.abort()
  clearTimeout(readingTimer)
  current = new AbortController()
  return current.signal
}
function clearRecords() {
  mine.value = []; inbox.value = []; departments.value = []; selected.value = reading.value = null
  confirming.value = loaded.value = false
}
function close() {
  current?.abort()
  clearTimeout(readingTimer)
  opened.value = saving.value = loading.value = false
  clearRecords()
  resetForm()
  error.value = message.value = ''
}
function blocked() {
  interrupt(); clearRecords()
  error.value = '申请或权限已变化，请刷新后重新核对。'
  loading.value = saving.value = false
}
function fault(e,signal) {
  if (!valid(signal)) return
  if (e.code === 40901 && e.data?.id) {
    tab.value='mine'
    saving.value=false
    refresh(e.data.id)
    return
  }
  if ([40301,40401,40901].includes(e.code)) return blocked()
  error.value = e.message || '暂时无法完成，请重试。'
  scroll.value?.scrollTo({top:0})
}
function select(r) {
  interrupt()
  selected.value = r?.id ?? null
  confirming.value = false
  reading.value = null
  error.value = message.value = ''
  scroll.value?.scrollTo({top:0})
}
function changeTab(next) {
  if (busy.value) return
  tab.value = next
  select(null)
}
function locate(id) {
  for (const [key,list] of [['mine',mine.value],['inbox',inbox.value]]) {
    const row = list.find(it => String(it.id) === String(id))
    if (row) {
      tab.value = key
      selected.value = row.id
      return true
    }
  }
  selected.value = null
  tab.value = 'mine'
  error.value = '该申请已失效或当前账号无权查看。'
  return false
}
async function refresh(id = selected.value, docId = null) {
  const signal = interrupt()
  loading.value = true
  error.value = message.value = ''
  reading.value = null
  confirming.value = false
  try {
    const value = await api.get(endpoint,{}, {signal,silent:true})
    if (!valid(signal)) return
    departments.value = value.departments || []
    mine.value = value.mine || []
    inbox.value = value.inbox || []
    loaded.value = true
    if (id != null && locate(id) && docId != null) await read(docId)
  } catch(e) {
    if (valid(signal)) clearRecords()
    fault(e,signal)
  } finally { if(valid(signal)) loading.value = false }
}
function open(id,docId) {
  if (!auth.hasMenu('kb') || sessionChanged() || saving.value) return
  close()
  owner = auth.profile.id; epoch = auth.sessionEpoch; permission = auth.profile.permission_revision
  opened.value = true
  tab.value = 'create'
  refresh(id === 'new' ? null : id,docId)
}
async function write(body) {
  if (busy.value || !current || !valid(current.signal)) return
  const signal = interrupt()
  const creating = !body.action
  const url = creating ? endpoint : endpoint + '/' + active.value.id + '/decision'
  saving.value = true
  error.value = message.value = ''
  try {
    const result = await api.post(url,body,{signal,silent:true})
    if(!valid(signal)) return
    if (creating) { resetForm(); tab.value = 'mine' }
    if (result.state === 'pending' && !creating) return blocked()
    const target = tab.value === 'mine' ? mine : inbox
    target.value = [result, ...target.value.filter(item => item.id !== result.id)]
    selected.value = result.id
    confirming.value = false
    message.value = creating ? '已发送申请，处理结果将通过通知告知你。' : '已' + ({approve:'授权',reject:'拒绝申请',revoke:'撤销授权',cancel:'撤回申请'})[body.action]
    nextTick(() => scroll.value?.scrollTo({top:0}))
  } catch(e) { fault(e,signal) }
  finally { if(valid(signal)) saving.value = false }
}
function create() {
  if (!validForm.value) return
  const {department_code,recipient_id,topic,purpose,assistant} = form
  write({department_code,recipient_id: recipient_id || undefined,topic,purpose,assistant:!!assistant})
}
function decide(change) {
  if (!active.value) return
  write({version:active.value.version,...change})
}
function leaveReader() {
  interrupt()
  reading.value = null
  scroll.value?.scrollTo({top:0})
}
async function read(docId) {
  const row = active.value
  const target = row?.documents?.find(d => String(d.id) === String(docId))
  if (tab.value !== 'mine' || !readable(row) || !target) {
    error.value = '该资料未获授权或已失效。'
    return
  }
  const signal = interrupt()
  loading.value = true
  error.value = message.value = ''
  try {
    const value = await api.get(endpoint + '/' + row.id + '/documents/' + target.id,{}, {signal,silent:true})
    if(!valid(signal)) return
    if(value.id !== target.id || value.version !== target.version || !readable(row) || !(Date.parse(value.expires_at) > Date.now())) return blocked()
    reading.value = value
    schedule()
    nextTick(() => scroll.value?.scrollTo({top:0}))
  } catch(e) { fault(e,signal) }
  finally { if(valid(signal)) loading.value = false }
}
function schedule() {
  const expires = Math.min(Date.parse(reading.value.expires_at),Date.parse(active.value.expires_at))
  clearTimeout(readingTimer)
  const delay = expires - Date.now()
  if (!(delay > 0)) return blocked()
  readingTimer = setTimeout(() => delay <= 20000 ? blocked() : verify(false),Math.min(20000, delay))
}
async function verify(toAssistant, docId) {
  const row = active.value
  if (!row || !readable(row)) return blocked()
  const signal = interrupt()
  try {
    const state = await api.get(endpoint,{}, {signal,silent:true})
    if (!valid(signal)) return false
    const latest = state.mine?.find(x => x.id === row.id)
    if(!readable(latest) || identity(latest) !== identity(row) || (toAssistant && (!latest.assistant || !latest.documents.some(d => d.id === docId))) ||
       (reading.value && !latest.documents.some(d => d.id === reading.value.id && d.version === reading.value.version))) return blocked()
    if(reading.value) schedule()
    return true
  } catch {
    if(valid(signal)) blocked()
    return false
  }
}
async function ask(docId) {
  if (!active.value?.assistant || !auth.canUseXiaoju || props.askDisabled || busy.value) return
  const target = active.value.documents.find(d => d.id === docId)
  if (!target || !await verify(true,docId) || props.askDisabled || !auth.canUseXiaoju) return
  close()
  const text = '查阅已授权的知识文档 #' + docId + '，请提炼关键要点并标注出处。'
  if (props.fromChat) emit('ask',text)
  else useAssistant().openDraft(text)
}
function foreground() {
  if (!reading.value) return
  if (document.hidden) leaveReader()
  else verify(false)
}
watch([() => auth.profile?.id,() => auth.sessionEpoch,() => auth.profile?.permission_revision], () => { if(opened.value) close() }, {flush:'sync'})
watch(() => route.query.share, share => {
  if (props.fromChat || route.name !== 'kb' || typeof share !== 'string') return
  open(share, route.query.doc_shared)
  const query = {...route.query}
  delete query.share
  delete query.doc_shared
  router.replace({query})
},{immediate:true})
watch(opened, flag => {
  if(flag) {
    window.addEventListener('focus', foreground)
    document.addEventListener('visibilitychange', foreground)
  } else cleanup()
})
function cleanup() {
  window.removeEventListener('focus', foreground)
  document.removeEventListener('visibilitychange', foreground)
}
onBeforeUnmount(() => {close();cleanup()})
</script>

<style scoped>
:global(.knowledge-share .el-drawer__body) { padding:0; overflow:hidden; }
.sharing { --edge:#e3e7ef; height:100%; display:flex; flex-direction:column; color:#24314a; background:#fff; font-size:14px; line-height:1.6; overflow-wrap:anywhere; }
header,.between,.document,nav,footer,.option { display:flex; align-items:center; gap:10px; }
header { padding:20px; }
header > i:first-child { display:grid; place-items:center; width:40px; height:40px; background:#edf2ff; color:var(--jc-brand); border-radius:12px; font-size:19px; }
header > div { flex:1; min-width:0; }
h2,h3,h4,p { margin:0; }
h2 { font-size:18px; }
h3 { font-size:18px; margin:12px 0 5px; }
h4 { font-size:15px; margin-bottom:8px; }
small,.meta { display:block; font-size:12px; color:#67758e; }
button.icon,.item,nav button,.link { border:none; background:none; color:inherit; font:inherit; cursor:pointer; }
button.icon { display:grid; place-items:center; width:36px; height:36px; border-radius:9px; font-size:17px; color:#67758e; flex:none; }
button.icon:hover,.item:hover { background:#f4f7fa; }
button:disabled { opacity:.5; cursor:default; }
nav { padding:0 20px; gap:20px; border-bottom:1px solid var(--edge); }
nav button { border-bottom:2px solid transparent; padding:8px 0 12px; color:#697690; }
nav button[aria-pressed=true] { color:var(--jc-brand); border-color:var(--jc-brand); font-weight:600; }
nav button span { display:inline-block; margin-left:5px; padding:1px 6px; border-radius:10px; font-size:11px; color:#996320; background:#fff3d9; }
.scroll { flex:1; min-height:0; overflow:auto; overscroll-behavior:contain; padding:20px; }
.link { color:var(--jc-brand); padding:4px 0; }
label { display:block; margin:18px 0 6px; font-weight:600; }
label small { display:inline; margin-left:6px; font-weight:400; }
input:not([type=checkbox]),textarea { width:100%; box-sizing:border-box; padding:9px 12px; border:1px solid #d6dce6; border-radius:8px; color:inherit; font:inherit; resize:vertical; }
input:focus,textarea:focus { outline:2px solid #3760b3; outline-offset:1px; }
:deep(.el-select__wrapper) { min-height:42px; border-radius:8px; }
.option { align-items:flex-start; margin:18px 0 12px; padding:14px; background:#f4f7fe; border-radius:10px; cursor:pointer; }
.option input { width:16px; height:16px; margin:3px 0 0; accent-color:var(--jc-brand); flex:none; }
.option small { display:block; margin-left:0; margin-top:2px; }
.between { justify-content:space-between; }
.item { display:block; width:100%; text-align:left; padding:15px 0; border-bottom:1px solid var(--edge); }
.item small { margin-top:4px; }
.badge { padding:2px 8px; font-size:12px; border-radius:12px; white-space:nowrap; background:#f0f2f6; color:#616f82; }
.pending,.warning { color:#875114; background:#fff4e3; }
.approved,.ok { color:#1a7356; background:#e9f8f2; }
.warning,.ok { padding:10px 12px; border-radius:8px; margin:0 0 15px; }
.request { border:1px solid var(--edge); padding:16px; border-radius:14px; background:#fafbfe; margin:14px 0 18px; }
.request p { margin:8px 0; white-space:pre-wrap; }
.request .reply { border-top:1px solid var(--edge); padding-top:9px; margin-bottom:0; margin-top:10px; }
.minor-action { margin-top:16px; }
.minor-action p { margin-bottom:12px; }
.document { padding:14px 0; border-bottom:1px solid var(--edge); }
.document>div { flex:1; min-width:0; }
.document button { min-height:36px; flex:none; }
.prose { margin-top:20px; line-height:1.9; white-space:pre-wrap; }
.empty { text-align:center; padding:60px 12px; color:#67758e; }
.empty>.el-icon { font-size:30px; color:#94a5bf; }
footer { justify-content:flex-end; border-top:1px solid var(--edge); padding:14px 20px max(14px,env(safe-area-inset-bottom)); }
@media(max-width:480px) {
  header,.scroll { padding:15px; }
  nav { padding:0 15px; gap:14px; font-size:13px; }
  .request { padding:12px; }
}
</style>
