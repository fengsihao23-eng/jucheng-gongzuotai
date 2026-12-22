<template>
  <el-dialog v-model="visible" title="小聚能办什么" width="min(720px, calc(100vw - 24px))" align-center append-to-body class="xj-business" @opened="focusSearch">
    <div v-if="access" class="scope" aria-label="当前账号权限">
      <strong v-if="access.roles?.length">{{ access.roles.join('、') }}</strong>
      <span v-if="access.scope_label">默认数据范围 · {{ access.scope_label }}</span>
      <span v-if="access.project_scope">项目范围 · {{ access.project_scope }}</span>
      <span v-if="access.business_views?.length">{{ access.business_views.join('、') }} · {{ access.business_scope }}</span>
    </div>
    <p class="intro">选择事项后可编辑草稿。项目和任务还需核对成员身份及分工。</p>
    <div class="filters">
      <el-input ref="searchInput" v-model="query" aria-label="搜索可办事项" placeholder="搜索当前账号可办的事项" clearable maxlength="80" />
      <el-select v-model="area" aria-label="选择业务模块" placeholder="全部业务" clearable filterable><el-option v-for="item in areas" :key="item.key" :value="item.key" :label="item.area" /></el-select>
    </div>
    <button v-if="canRoster(auth) && (!area || area === 'hr') && (!query || /档案|人事|登记|员工|入职/.test(query))"
      class="operation roster-op" type="button" @click="visible = false; emit('pick', rosterPrompt)">
      <span><strong>录入员工档案</strong><small>人事中心 · 附上登记表或填写带字段名的资料</small></span>
      <span class="mode confirm">需确认 →</span>
    </button>
    <p v-if="feedbackHint" class="hint" role="status">{{ feedbackHint }}</p>
    <div v-loading="loading && !items.length" class="options" aria-label="可办事项列表" :aria-busy="loading">
      <p v-if="failed" class="empty">暂时无法读取可办事项。<el-button link type="primary" @click="load()">重试</el-button></p>
      <p v-else-if="!loading && !items.length" class="empty" role="status">
        <template v-if="query || area">当前范围没有匹配的事项。<el-button link type="primary" @click="reset">查看全部可办事项</el-button></template>
        <template v-else>当前账号暂无可办事项。如需开通，请联系管理员核对角色和个人授权。</template>
      </p>
      <button v-for="item in items" :key="item.operation_id" type="button" class="operation" @click="pick(item)">
        <span><strong>{{ actionTitle(item) }}</strong><small>{{ item.area }}</small></span>
        <span class="mode" :class="item.effect">{{ item.needs_confirmation ? '需确认' : item.effect === 'query' ? '查询' : '可直接办' }}<span aria-hidden="true"> →</span></span>
      </button>
    </div>
    <template #footer>
      <div class="footer"><span v-if="total">{{ items.length }} / {{ total }} 项</span><el-button v-if="items.length < total" :loading="loading" @click="load(true)">显示更多</el-button><el-button @click="visible = false">关闭</el-button></div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import api from '@/api/client'
import { canRoster, rosterPrompt } from '../hr/roster'
import { useAuth } from '@/store/auth'
const auth = useAuth()

const props = defineProps({ modelValue: Boolean, from: String, access: Object })
const emit = defineEmits(['update:modelValue', 'pick'])
const visible = computed({ get: () => props.modelValue, set: value => emit('update:modelValue', value) })
const query = ref(''), area = ref(''), areas = ref([]), items = ref([]), total = ref(0), loading = ref(false), failed = ref(false), searchInput = ref()
const feedbackHint = computed(() => {
  if (area.value === 'operations' || (!area.value && /运营任务|任务反馈|反馈任务/.test(query.value))) return props.access?.feedback_reason
  return ''
})
let version = 0, needsContext = true
function focusSearch() {
  if (window.matchMedia('(pointer: fine)').matches) searchInput.value?.focus()
}
function reset() {
  needsContext = false
  area.value = ''
  query.value = ''
}

function actionTitle(item) { return item.title.startsWith(item.area + ' · ') ? item.title.slice(item.area.length + 3) : item.title }
async function load(append = false) {
  const current = ++version
  loading.value = true; failed.value = false
  if (!append) { items.value = []; total.value = 0 }
  try {
    const result = await api.get('/assistant/business/capabilities', { query: query.value, area: area.value || '', limit: 24, offset: append ? items.value.length : 0 }, { silent: true })
    if (current !== version || !visible.value) return
    areas.value = result.areas; total.value = result.total_matches
    items.value = append ? [...items.value, ...result.operations] : result.operations
    if (needsContext) {
      needsContext = false
      const path = (props.from || '').split(/[?#]/)[0]
      const match = [...result.areas].filter(item => item.page !== '/' && (path === item.page || path.startsWith(item.page + '/'))).sort((a, b) => b.page.length - a.page.length)[0]
      if (match && !query.value && !area.value) area.value = match.key
    }
  } catch {
    if (current !== version) return
    failed.value = true
    areas.value = []
    items.value = []
    total.value = 0
  }
  finally { if (current === version) loading.value = false }
}
function pick(item) {
  visible.value = false
  const scope = item.area === '运营项目与重点任务' && props.from?.startsWith('/operations/') ? '结合我刚才打开的运营项目，' : ''
  emit('pick', `${scope}帮我${actionTitle(item)}。`)
}
watch([visible, query, area, () => props.from], ([open, q, , from], [wasOpen, oldQuery, , oldFrom], onCleanup) => {
  // 关闭、切换模块及输入关键词时立刻清掉旧操作，不能在下一次请求期间选中旧结果。
  version++
  items.value = []
  total.value = 0
  loading.value = open
  failed.value = false
  if (!open || from !== oldFrom) {
    reset()
    areas.value = []
    needsContext = true
  }
  if (!open) return
  if (wasOpen && q !== oldQuery && q) {
    needsContext = false
    const timer = setTimeout(() => load(), 180)
    onCleanup(() => clearTimeout(timer))
  } else load()
})
</script>

<style scoped>
.scope { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; margin: 0 0 5px; line-height: 1.6; font-size: 13px; overflow-wrap: anywhere; color: var(--jc-ink-2); }
.scope strong { color: var(--jc-brand); }
.hint { font-size: 13px; margin: 0 0 12px; line-height: 1.6; color: var(--jc-warn); }
.intro { font-size: 13px; margin: 0 0 12px; color: var(--jc-ink-2); line-height: 1.65; }
.filters { display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(0, 1fr); gap: 8px; margin-bottom: 12px; }
.options { min-height: 86px; max-height: min(45dvh, 390px); overflow: auto; display: grid; grid-template-columns: minmax(0,1fr); align-content: start; gap: 6px; }
.operation { display: flex; justify-content: space-between; align-items: center; gap: 10px; width: 100%; color: var(--jc-ink); font: inherit; padding: 9px 11px; text-align: left; background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: 7px; cursor: pointer; }
.operation > span:first-child { min-width: 0; overflow-wrap: anywhere; }
.roster-op { margin-bottom: 7px; }
.operation:hover, .operation:focus-visible { border-color: var(--jc-brand); }.operation strong, .operation small { display: block; }.operation small { color: var(--jc-ink-3); margin-top: 2px; }.mode { color: var(--jc-ink-3); font-size: 12px; flex-shrink: 0; }.mode.confirm { color: var(--jc-warn); }.mode.execute { color: var(--jc-brand); }
.empty { text-align: center; color: var(--jc-ink-2); padding: 12px; }.footer { display: flex; gap: 8px; flex-wrap: wrap; justify-content: end; align-items: center; }.footer span { margin-right: auto; color: var(--jc-ink-3); font-size: 12px; }.footer .el-button + .el-button { margin: 0; }
@media(max-width: 520px) {
  .filters { grid-template-columns: minmax(0, 1fr); }
  .options { max-height: 38dvh; }
}
:global(.xj-business.el-dialog) { max-height: calc(100dvh - 20px); display: flex; flex-direction: column; }
:global(.xj-business .el-dialog__body) { overflow: auto; }
:global(.xj-business .el-dialog__footer) { padding-top: 12px; }
</style>
