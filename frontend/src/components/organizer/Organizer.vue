<template>
  <aside v-if="hint && !opened && !quiet" class="organizer-hint jc-noprint" aria-label="本页待核对" data-audit-private>
    <el-icon><MagicStick /></el-icon>
    <button type="button" class="prompt" @click="open(hint.id)">
      <b>小聚整理</b>
      <span>{{ hint.title }}</span>
      <strong>{{ pending }} 项待核对 <el-icon><ArrowRight /></el-icon></strong>
    </button>
    <button type="button" class="later" aria-label="稍后处理本页提醒" @click="snooze(hint)">稍后处理</button>
  </aside>
  <el-drawer v-model="opened" size="min(620px, 100vw)" append-to-body destroy-on-close :with-header="false"
    :close-on-click-modal="!saving" :close-on-press-escape="!saving" class="organizer-drawer" title="小聚整理">
    <section class="organizer" aria-label="小聚整理中心" data-audit-private>
      <header>
        <div class="head">
          <el-icon class="mark"><MagicStick /></el-icon>
          <div><h2>小聚整理</h2><small>{{ activeLabel }}</small></div>
          <button type="button" class="icon" aria-label="刷新整理清单" title="刷新" :disabled="busy" @click="fetchPage()">
            <el-icon :class="{ 'is-loading': loading }"><Refresh /></el-icon>
          </button>
          <button type="button" class="icon" aria-label="关闭小聚整理" :disabled="saving" @click="opened = false"><el-icon><Close /></el-icon></button>
        </div>
        <div class="scope" role="group" aria-label="整理范围">
          <button v-if="pageModule" type="button" :aria-pressed="local" :disabled="saving" @click="changeScope(true)">本页</button>
          <button type="button" :aria-pressed="!local" :disabled="saving" @click="changeScope(false)">全部模块</button>
          <el-button v-if="!forbidden" class="run" type="primary" :loading="working" :disabled="busy" @click="run">
            {{ module ? '整理本模块' : '整理全部模块' }}
          </el-button>
        </div>
        <div class="filters">
          <el-select v-if="!local" v-model="selectedModule" aria-label="按模块筛选" filterable clearable :disabled="saving"
            placeholder="全部模块" @change="changeFilter">
            <el-option v-for="m in modules" :key="m.key" :value="m.key" :label="m.label" />
          </el-select>
          <el-input v-model="query" clearable :prefix-icon="Search" aria-label="搜索整理清单" maxlength="100"
            placeholder="搜索标题或关键词" :disabled="saving" @input="searchSoon" @keyup.enter="changeFilter" />
        </div>
        <nav aria-label="整理状态">
          <button type="button" v-for="item in tabs" :key="item.value" :aria-pressed="state === item.value" :disabled="saving"
            @click="changeState(item.value)">{{ item.name }} <span>{{ counts[item.value] || 0 }}</span></button>
        </nav>
      </header>
      <div ref="list" class="entries" :aria-busy="loading">
        <p v-if="notice" role="status" class="result">{{ notice }}</p>
        <p v-if="failure" role="alert" class="error">{{ failure }}
          <el-button type="primary" link :disabled="busy" @click="fetchPage()">重新获取</el-button>
        </p>
        <div v-if="loading && !rows.length" class="waiting" role="status">
          <p>{{ module ? '正在核对本模块的记录…' : '正在核对各模块的记录…' }}</p>
          <el-skeleton :rows="4" animated />
        </div>
        <div v-else-if="!rows.length && !failure" class="empty">
          <el-icon><CircleCheck /></el-icon>
          <b>{{ query ? '没有找到匹配的内容' : state === 'pending' ? '当前范围没有待核对项' : '暂无记录' }}</b>
          <button v-if="query" type="button" @click="query=''; changeFilter()">清除搜索</button>
          <button v-else-if="local" type="button" @click="changeScope(false)">查看全部模块</button>
        </div>
        <OrganizerItem v-for="item in rows" :key="item.id + ':' + item.version"
          :item="item" :expanded="expanded === item.id" :busy="busy" :deferred="deferred.has(item.version)"
          :error="itemError.id === item.id ? itemError.message : ''"
          @toggle="expanded = expanded === item.id ? '' : item.id" @visit="visit"
          @defer="snooze(item)" @decide="(action, target) => decide(item,action,target)" />
      </div>
      <footer v-if="total > size">
        <el-pagination size="small" layout="prev, pager, next" :total="total" :disabled="busy" :pager-count="5"
          :current-page="page" :page-size="size" @current-change="value => { page = value; fetchPage() }" />
      </footer>
    </section>
  </el-drawer>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowRight, CircleCheck, Close, MagicStick, Refresh, Search } from '@element-plus/icons-vue'
import { useRoute, useRouter } from 'vue-router'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'
import { announceBusinessChange, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { currentModule, permittedModule, safePath } from './access'
import OrganizerItem from './OrganizerItem.vue'

const props = defineProps({ moduleKey:String, quiet:Boolean })
const auth = useAuth(), route = useRoute(), router = useRouter()
const pageModule = computed(() => currentModule(auth,route,props.moduleKey))
const owner = auth.profile?.id, epoch = auth.sessionEpoch, revision = auth.profile?.permission_revision
let timer, controller, disposed = false, generation = 0
const valid = () => !disposed && !sessionChanged() && owner === auth.profile?.id && epoch === auth.sessionEpoch &&
  revision === auth.profile?.permission_revision && auth.profile?.workbench_enabled !== false
const opened = ref(false), local = ref(true), selectedModule = ref(''), query = ref(''), state = ref('pending')
const loading = ref(false), saving = ref(false), working = ref(false), forbidden = ref(false)
const busy = computed(() => loading.value || saving.value || working.value)
const modules = ref([]), rows = ref([]), counts = ref({}), total = ref(0), page = ref(1), size = 20
const list = ref(), expanded = ref(''), failure = ref(''), notice = ref(''), itemError = ref({})
const module = computed(() => local.value ? pageModule.value : selectedModule.value || '')
const activeLabel = computed(() => modules.value.find(m => m.key === module.value)?.label ||
  (local.value ? route.meta.title : '全部模块'))
const tabs = computed(() => [
  {value:'pending',name:local.value ? '待核对' : '我的待核对'},
  {value:'linked',name:'已关联'}, {value:'ignored',name:'不关联'},
])
const pending = ref(0), preview = ref([])
const hint = computed(() => preview.value.find(item => !deferred.value.has(item.version)))
const storage = 'jc_organizer_deferred_' + owner
const deferred = ref(new Set())
try {
  const versions = JSON.parse(sessionStorage.getItem(storage) || '[]')
  if (Array.isArray(versions)) deferred.value = new Set(versions.filter(v => typeof v === 'string' && v.length === 64))
} catch { /* 本次会话内仍可暂缓 */ }
function snooze(item) {
  if (busy.value || item.state !== 'pending' || !valid()) return
  const key = item.version
  if (deferred.value.has(key)) deferred.value.delete(key)
  else deferred.value.add(key)
  try { sessionStorage.setItem(storage,JSON.stringify([...deferred.value].slice(-200))) } catch { /* 不写业务内容 */ }
  if (opened.value && expanded.value === item.id) expanded.value = rows.value.find(r => !deferred.value.has(r.version))?.id || ''
}
function resetData() {
  preview.value = []
  pending.value = total.value = 0
  modules.value = rows.value = []
  counts.value = {}
  itemError.value = {}
  expanded.value = ''
  notice.value = ''
}
function stop() {
  clearTimeout(timer)
  controller?.abort()
  generation++
  loading.value = false
}
function rejected(e) {
  if (e.code !== 40301 && e.code !== 40401) return false
  resetData()
  forbidden.value = true
  failure.value = '当前清单已不可用，请重新获取。'
  return true
}
function normalize(item) {
  if (!item?.id || !item.version || !permittedModule(auth,item.module)) return null
  if (item.state === 'pending' && !item.reviewer) return null
  const path = safePath(auth,router,item.path)
  if (item.path && !path) return null
  const targets = (item.targets || []).flatMap(target => {
    const link = safePath(auth,router,target.path)
    return target.path && !link ? [] : [{ ...target, id:String(target.id), path:link }]
  })
  return { ...item, path, targets, selected:item.selected == null ? '' : String(item.selected) }
}
async function fetchPage(prefer = '') {
  if (!valid() || saving.value) return
  stop()
  if ((!opened.value || local.value) && !pageModule.value) { resetData(); return }
  if (module.value && !permittedModule(auth,module.value)) { resetData(); return }
  const request = generation
  controller = new AbortController()
  const visible = opened.value
  loading.value = true
  failure.value = ''
  itemError.value = {}
  const params = { module:module.value || undefined, state:state.value, page:page.value, size, q:query.value.trim() || undefined }
  try {
    const result = await api.get('/organizer',params,{silent:true,signal:controller.signal})
    if (!valid() || request !== generation) return
    forbidden.value = false
    const allowed = (result.modules || []).filter(m => permittedModule(auth,m.key))
    const entries = (result.items || []).filter(item => !params.module || item.module === params.module).map(normalize).filter(Boolean)
    if (params.module === pageModule.value && !params.q) {
      pending.value = Number(result.counts?.pending || 0)
      if (params.state === 'pending' && params.page === 1) preview.value = entries.filter(item=>item.state==='pending')
    }
    if (!visible) return
    modules.value = allowed
    counts.value = result.counts || {}
    total.value = Number(result.total || 0)
    if (!entries.length && page.value > Math.max(1,Math.ceil(total.value / size))) {
      page.value = Math.max(1,Math.ceil(total.value/size))
      return fetchPage()
    }
    rows.value = entries
    const first = state.value === 'pending' ? entries.find(item=>!deferred.value.has(item.version)) : null
    expanded.value = entries.some(item=>item.id === prefer) ? prefer : first?.id || ''
    nextTick(() => { if (list.value && !prefer) list.value.scrollTop = 0 })
  } catch (e) {
    if (request !== generation || !valid()) return
    if (!rejected(e)) {
      failure.value = '暂时无法读取整理清单。'
      if (!visible) { preview.value = []; pending.value = 0 }
    }
  } finally { if (request === generation) loading.value = false }
}
function changeFilter() {
  page.value = 1
  rows.value = []
  total.value = 0
  notice.value = ''
  fetchPage()
}
function searchSoon() {
  stop()
  loading.value = true
  rows.value = []
  total.value = 0
  timer = setTimeout(changeFilter,260)
}
function changeScope(value) {
  local.value = value
  selectedModule.value = query.value = ''
  state.value = 'pending'
  changeFilter()
}
function changeState(value) {
  state.value = value
  changeFilter()
}
function open(id = '', all = false) {
  if (!valid()) return
  local.value = !!pageModule.value && !all
  selectedModule.value = query.value = notice.value = ''
  state.value = 'pending'
  page.value = 1
  opened.value = true
  fetchPage(id)
}
watch(opened, value => {
  if (value) return
  stop()
  local.value = true
  query.value = selectedModule.value = notice.value = ''
  page.value = 1
  state.value = 'pending'
  rows.value = modules.value = []
  fetchPage()
})
function visit(path) {
  const link = safePath(auth,router,path)
  if (!link || saving.value) return
  opened.value = false
  router.push(link)
}
async function write(endpoint, body, item) {
  if (!valid() || !opened.value || busy.value || forbidden.value) return
  const request = generation
  saving.value = true
  itemError.value = {}
  failure.value = notice.value = ''
  working.value = !item
  try {
    const result = await api.post(endpoint,body,{silent:true,timeout:120000})
    if (!valid() || request !== generation) return
    notice.value = item ? ({ link:'已确认关联。',ignore:'已保留为独立记录。',reopen:'已移回待核对。' })[body.action]
      : '本次新增自动关联 ' + (result.linked || 0) + ' 项。'
    saving.value = working.value = false
    rows.value = []
    announceBusinessChange()
  } catch (e) {
    if (!valid() || request !== generation) return
    if (!rejected(e)) {
      if (item) itemError.value = { id:item.id, message:e.message || '操作失败，请重试。' }
      else failure.value = e.message || '整理失败，请重试。'
    }
  } finally { saving.value = working.value = false }
}
function decide(item,action,target) {
  if (!item.reviewer || item.native || !rows.value.includes(item) || !permittedModule(auth,item.module)) return
  if (action === 'link' && !item.targets.some(t=>t.id===target)) return
  if (action === 'reopen' && (item.state === 'pending' || item.automatic)) return
  if (action === 'ignore' && item.state === 'ignored') return
  write('/organizer/decisions',{module:item.module,id:item.id,version:item.version,action,target_id:target},item)
}
function run() { write('/organizer/run',{module:module.value}) }
watch([pageModule, () => route.query.organize], ([key, jump], [priorKey, priorJump]) => {
  if (key === priorKey && priorJump === '1' && !jump && opened.value) return
  stop()
  resetData()
  if (jump === '1' && route.name === 'account') {
    open('',true)
    const query = { ...route.query }
    delete query.organize
    router.replace({ query })
  } else if (opened.value) opened.value = false
  else if (key) fetchPage()
}, {immediate:true})
useBusinessRefresh(() => fetchPage(expanded.value),{enabled:() => valid() && !saving.value})
onBeforeUnmount(() => { disposed = true; stop(); resetData(); deferred.value.clear() })
defineExpose({open,pending})
</script>

<style scoped>
.organizer-hint {
  display:flex; align-items:center; gap:10px; margin:13px var(--jc-page-pad) 0; padding:9px 14px;
  border:1px solid #dae3ef; border-radius:10px; background:#f4f7fd; color:#254780; font-size:13px;
}
.organizer-hint .el-icon { flex:none; }
.organizer-hint > .el-icon { font-size:18px; }
.organizer-hint button,:where(.organizer header, .organizer .empty) button:not(.el-button) { font:inherit; border:none; cursor:pointer; background:none; color:inherit; padding:0; }
.organizer-hint .prompt { flex:1; min-width:0; display:flex; align-items:center; text-align:left; gap:10px; }
.prompt b,.prompt strong { flex:none; }
.prompt span { color:#3d4e66; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.prompt strong { display:flex; align-items:center; gap:4px; font-weight:550; margin-left:auto; }
.organizer-hint .later { flex:none; border-left:1px solid #d2dce9; color:#617189; padding:3px 0 3px 12px; font-size:12px; }
.organizer-hint button:hover,.organizer .empty button:hover { text-decoration:underline; }
:global(.organizer-drawer.el-drawer) { --el-drawer-padding-primary:0; }
:global(.organizer-drawer .el-drawer__body) { padding:0; overflow:hidden; }
.organizer { height:100%; display:flex; flex-direction:column; color:#22314c; background:#f6f8fb; }
.organizer header { flex:none; background:white; border-bottom:1px solid #e6eaf0; padding:22px 22px 0; }
.head,.filters,.scope,nav { display:flex; align-items:center; gap:10px; }
.head .mark { width:40px; height:40px; border-radius:12px; background:#eaf0fb; font-size:21px; color:var(--jc-brand); }
.head h2 { font-size:19px; margin:0 0 3px; line-height:1.3; }
.head small { font-size:12px; color:#69758b; }
.head div { flex:1; }
.head .icon { width:34px; height:34px; border-radius:8px; font-size:18px; display:grid; place-items:center; color:#58657a; }
.head .icon:hover { background:#f0f3f8; }
.scope { margin:22px 0 14px; gap:5px; font-size:13px; }
.scope button:not(.el-button) { border-radius:8px; padding:8px 12px; color:#616f82; }
.scope button[aria-pressed=true]:not(.el-button) { color:var(--jc-brand); background:#ebf0fa; font-weight:550; }
.scope .run { margin-left:auto; font-size:13px; border-radius:8px; }
.filters .el-select { max-width:40%; }
nav { gap:20px; padding-top:10px; font-size:14px; }
nav button:not(.el-button) { display:flex; align-items:center; gap:5px; color:#636f80; padding:9px 0 12px; border-bottom:2px solid transparent; }
nav button[aria-pressed=true]:not(.el-button) { color:var(--jc-brand); font-weight:600; border-color:currentColor; }
nav span { color:#657996; font-size:12px; font-weight:400; }
.entries { flex:1; min-height:0; display:flex; flex-direction:column; gap:12px; padding:18px 20px; overflow:auto; overscroll-behavior:contain; }
.waiting { color:#657996; font-size:13px; }
.result,.error { margin:0; padding:10px 12px; border-radius:9px; background:#e8f4ee; font-size:13px; color:#26664d; }
.error { background:#fff3ee; color:#8d361c; }
.empty { display:grid; place-items:center; gap:12px; margin:auto; padding:20px; color:#627288; font-weight:500; }
.empty .el-icon { font-size:36px; color:#718db4; }
.empty button:not(.el-button) { color:var(--jc-brand); font-size:13px; }
footer { flex:none; display:flex; justify-content:center; padding:12px 8px max(12px,env(safe-area-inset-bottom)); border-top:1px solid #e8ebef; background:white; }
@media(max-width:550px) {
  .organizer-hint { padding:9px 10px; gap:6px; font-size:12px; }
  .organizer-hint .prompt { gap:6px; }
  .prompt b { display:none; }
  .organizer header { padding:14px 13px 0; }
  .head .icon { width:36px; height:36px; }
  .scope { margin:14px 0 10px; font-size:12px; }
  .scope button:not(.el-button),.scope .run { padding-inline:9px; min-height:36px; }
  .filters { gap:6px; }
  .filters :deep(.el-input__wrapper), .filters :deep(.el-select__wrapper) { min-height:36px; }
  nav { font-size:13px; gap:16px; }
  .entries { padding:12px; }
}
</style>
