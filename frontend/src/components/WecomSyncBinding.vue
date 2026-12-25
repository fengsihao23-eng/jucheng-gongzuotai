<template>
  <el-dialog :model-value="true" :title="source ? '核对列映射' : '绑定企业微信资料'"
             width="min(850px, 96vw)" top="6vh" destroy-on-close :close-on-click-modal="false" @close="emit('close')">
    <form class="binding" @submit.prevent>
      <section v-if="!source" class="step">
        <div class="step-title">选择{{ module.label }}的资料</div>
        <div class="search-controls">
          <el-select v-model="kind" aria-label="搜索范围">
            <el-option label="在线文档" value="doc" />
            <el-option label="微盘" value="disk" />
          </el-select>
          <el-input v-model="keyword" maxlength="120" placeholder="搜索文件名或关键词" aria-label="企微资料关键词" @keyup.enter="search()" />
          <el-button :loading="pending === 'search'" @click="search()">搜索</el-button>
        </div>
        <div v-if="results" class="search-results">
          <p class="subtle">企业微信返回 {{ results.items.length }} 项可接入资料 · {{ searchTime }}</p>
          <div v-for="item in results.items" :key="item.url || item.file_id" class="search-result">
            <button type="button" :class="{ chosen: item.url ? item.url === form.url : item.file_id === form.file_id }" @click="choose(item)">
              <span>{{ item.title }}</span>
              <small>{{ types[item.kind] || item.kind }}{{ item.existing ? ' · 已接入' : '' }}</small>
            </button>
            <el-button v-if="item.url" tag="a" :href="item.url" target="_blank" rel="noopener noreferrer" size="small" :icon="Link"
                       :aria-label="'打开企微原文件 ' + item.title">打开原文件</el-button>
          </div>
          <div v-if="!results.items.length" class="jc-muted">当前机器人授权范围内未找到可接入的资料</div>
          <p v-if="results.skipped" class="subtle">另外 {{ results.skipped }} 项为暂不可接入的类型。</p>
          <el-button v-if="results.next_cursor" text size="small" :loading="pending === 'search'" @click="search(results.next_cursor)">下一页</el-button>
        </div>
        <label class="field-label">
          企业微信资料链接
          <el-input v-model="form.url" :placeholder="form.file_id ? '已选择微盘文件' : '也可粘贴具体文档或表格链接'"
                    maxlength="1000" @input="setUrl" />
        </label>
        <el-button :disabled="!form.url.trim() && !form.file_id" :loading="pending === 'inspect'" @click="inspect()">
          检查资料
        </el-button>
        <el-alert v-if="isExisting" title="此工作簿已是当前模块的固定来源" type="info" :closable="false">
          <a :href="module.existing_workbook.original_url" target="_blank" rel="noopener noreferrer">打开企微原文件</a>
        </el-alert>
      </section>

      <section v-if="hasTarget || task" class="step agent-step">
        <div class="mapping-heading">
          <div>
            <div class="step-title">小聚导入助手</div>
            <p class="subtle">自动检查来源、定位表头并校验编号与关联，提交草案供核对。</p>
          </div>
          <el-button type="primary" plain :icon="MagicStick" :loading="pending === 'analyze'" :disabled="!hasTarget || isRunning"
                     @click="startAnalysis">{{ task ? '重新分析' : '交给小聚分析' }}</el-button>
        </div>
        <el-input v-if="hasTarget" v-model="instruction" type="textarea" :rows="2" maxlength="600" aria-label="导入要求"
                  placeholder="选填，例如只同步 2026 年子表，保留凭证号和金额，并按合同编号关联" />
        <div v-if="task" class="agent-trace" role="status">
          <div class="trace-heading">
            <strong>{{ taskStatus[task.status] }}</strong>
            <span class="subtle">{{ task.result?.inspection?.sheet_name || task.result?.inspection?.title }}</span>
          </div>
          <ol v-if="task.steps.length">
            <li v-for="(step, index) in task.steps" :key="index" :class="'trace-' + step.status">
              <span class="trace-dot" />
              <span><b>{{ step.title }}</b><small v-if="step.message">{{ step.message }}</small></span>
            </li>
          </ol>
          <p v-else-if="isRunning" class="subtle">任务已启动，可关闭窗口后回来查看。</p>
          <p v-if="task.message" class="subtle">{{ task.message }}</p>
          <a v-if="task.authorization_url" :href="task.authorization_url" target="_blank" rel="noopener noreferrer">
            {{ task.authorization_label || '打开企业微信授权' }}
          </a>
          <template v-if="task.result?.report">
            <div class="agent-counts">
              <span>读取 <b>{{ task.result.report.total }}</b></span>
              <span>通过 <b>{{ task.result.report.eligible }}</b></span>
              <span>待核对 <b>{{ task.result.report.review }}</b></span>
            </div>
            <ul v-if="task.result.report.issues.length" class="agent-issues">
              <li v-for="issue in task.result.report.issues" :key="issue.message">{{ issue.message }} · {{ issue.count }} 条</li>
            </ul>
          </template>
          <el-button v-if="task.status === 'ready'" type="primary" link @click="applyAnalysis">应用草案，继续核对</el-button>
        </div>
      </section>

      <el-alert v-if="source?.sync_block" type="warning" :closable="false" title="重新确认企业微信来源"
        description="请核对原表和授权。保存后先查看预览，确认发布后再从「同步设置」开启定时同步并选择可见部门。" />
      <el-alert v-else-if="review && source" type="warning" :closable="false"
        title="核对本次异常" description="检查表头、唯一键和关联字段。资料内容有误时，请先在企微原件中修正。保存映射后需重新核对预览。" />
      <section v-if="info || source" class="step">
        <div class="step-title">{{ info?.mode === 'document' ? '确认正文来源' : '选择子表与表头' }}</div>
        <label v-if="!source" class="field-label">
          工作台显示名称
          <el-input v-model="form.title" maxlength="200" />
        </label>
        <div v-if="info?.mode !== 'document' && source?.mode !== 'document'" class="table-controls">
          <label class="field-label">
            子表
            <el-select v-model="form.sheet_id" :disabled="!!source" placeholder="选择实际子表" @change="checked = false">
              <el-option v-for="table in info?.tables || []" :key="table.id" :label="table.name" :value="table.id" />
              <el-option v-if="source && !info?.tables?.length" :label="source.sheet_name" :value="source.sheet_id" />
            </el-select>
          </label>
          <label class="field-label" v-if="(info?.kind || source?.kind) !== 'smartsheet'">
            表头行号
            <el-input-number v-model="form.header_row" :min="1" :max="200" controls-position="right" @change="checked = false" />
          </label>
          <el-button :disabled="!form.sheet_id" :loading="pending === 'inspect'" @click="inspect()">检查表头</el-button>
        </div>
        <el-button v-else-if="source && !checked" :loading="pending === 'inspect'" @click="inspect()">重新检查文档</el-button>
      </section>

      <section v-if="checked" class="step">
        <div v-if="info.mode === 'table'" class="mapping-heading">
          <div>
            <div class="step-title">核对同步列与唯一标识</div>
            <p class="subtle">可组合多个稳定字段。用同一列的业务编号关联工作台记录。</p>
          </div>
        </div>
        <template v-if="info.mode === 'table'">
          <p v-if="draftApplied" class="subtle">已填入小聚验证的草案，核对后可编辑再绑定。</p>
          <el-checkbox v-if="info.kind === 'smartsheet'" v-model="builtIn">以企业微信记录 ID 作为唯一标识</el-checkbox>
          <div v-if="narrow" class="mapping-cards">
            <div v-for="row in info.columns" :key="row.id">
              <b>{{ row.label }}</b> <small>{{ row.id }}</small>
              <p>样例 · {{ firstValue(row.id) }}</p>
              <el-checkbox :model-value="form.columns.includes(row.id)" :disabled="!row.mappable"
                :aria-label="'同步 ' + row.label" @change="toggleColumn(row.id, $event)">同步</el-checkbox>
              <el-checkbox :model-value="form.keys.includes(row.id)" :disabled="builtIn || !form.columns.includes(row.id)"
                :aria-label="'唯一键 ' + row.label" @change="toggleKey(row.id, $event)">唯一键</el-checkbox>
              <el-select :model-value="relationOf(row.id)" clearable placeholder="不关联业务字段"
                :disabled="!form.columns.includes(row.id)" :aria-label="'关联 ' + row.label" @change="setRelation(row.id, $event)">
                <el-option v-for="[key,label] in Object.entries(availableRelations)" :key="key" :value="key" :label="label" />
              </el-select>
            </div>
          </div>
          <el-table v-else :data="info.columns" max-height="350" size="small" class="mapping-table">
            <el-table-column label="源表字段" min-width="145">
              <template #default="{ row }"><b>{{ row.label }}</b><small class="column-id">{{ row.id }}</small></template>
            </el-table-column>
            <el-table-column label="样例" min-width="145" show-overflow-tooltip>
              <template #default="{ row }">{{ firstValue(row.id) }}</template>
            </el-table-column>
            <el-table-column label="同步" width="64" align="center">
              <template #default="{ row }">
                <el-checkbox :model-value="form.columns.includes(row.id)" :aria-label="'同步 ' + row.label"
                             :disabled="!row.mappable" @change="toggleColumn(row.id, $event)" />
              </template>
            </el-table-column>
            <el-table-column label="唯一键" width="70" align="center">
              <template #default="{ row }">
                <el-checkbox :model-value="form.keys.includes(row.id)" :aria-label="'唯一键 ' + row.label"
                             :disabled="builtIn || !form.columns.includes(row.id)" @change="toggleKey(row.id, $event)" />
              </template>
            </el-table-column>
            <el-table-column label="关联字段" min-width="164">
              <template #default="{ row }">
                <el-select :model-value="relationOf(row.id)" size="small" clearable placeholder="无"
                           :disabled="!form.columns.includes(row.id)" :aria-label="'关联 ' + row.label"
                           @change="setRelation(row.id, $event)" @clear="setRelation(row.id, '')">
                  <el-option v-for="[key, label] in Object.entries(availableRelations)" :key="key" :label="label" :value="key" />
                </el-select>
              </template>
            </el-table-column>
          </el-table>
        </template>
        <template v-else>
          <div class="step-title">核对文档关联</div>
          <pre v-if="info.text" class="text-sample">{{ info.text }}</pre>
          <p class="subtle">可以填写与这份文档对应的工作台编号。全文在读取后进入发布预览。</p>
        </template>
        <p v-if="availableRelations.vehicle" class="vehicle-note">关联车辆请使用完整车牌号，不能只填尾号。每行对应不同车辆时，请选择包含完整车牌的源表字段。</p>
        <p v-if="blockedVehicle" class="vehicle-note">当前账号不能调整这份资料的车辆关联，未更改已有配置。</p>
        <details class="fixed-links">
          <summary>设置整份资料的固定关联</summary>
          <div class="fixed-grid">
            <label v-for="[key, label] in Object.entries(availableRelations)" :key="key" class="field-label">
              {{ label }}
              <el-input v-model="form.fixed[key]" maxlength="64" :aria-label="'固定关联 ' + label" :placeholder="key === 'vehicle' ? '仅整份资料属于同一车辆时填写' : ''" :disabled="!!form.links[key]" />
            </label>
          </div>
        </details>
      </section>
      <el-alert v-if="problem" :title="problem.message" type="warning" :closable="false" show-icon>
        <a v-if="problem.data?.authorization_url" :href="problem.data.authorization_url" target="_blank" rel="noopener noreferrer">
          {{ problem.data.authorization_label || '打开企业微信授权' }}
        </a>
      </el-alert>
    </form>
    <template #footer>
      <el-button @click="emit('close')">取消</el-button>
      <el-button type="primary" :disabled="!canSave" :loading="pending === 'save'" @click="save">
        {{ source ? '保存映射并读取预览' : '绑定并读取预览' }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { Link, MagicStick } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { useMediaQuery } from '@/composables/useMediaQuery'

const props = defineProps({ module: { type: Object, required: true }, source: Object, review: Boolean })
const auth = useAuth()
const narrow = useMediaQuery('(max-width: 760px)')
const availableRelations = computed(() => Object.fromEntries(Object.entries(props.module.relations || {})
  .filter(([key]) => key !== 'vehicle' || auth.hasSection('hr','vehicles'))))
const emit = defineEmits(['close', 'saved'])
const endpoint = '/wecom-sync/modules/' + props.module.key
const types = { sheet: '在线表格', smartsheet: '智能表格', smartpage: '智能文档', doc: '在线文档', file: '微盘文件' }
const kind = ref('doc'), keyword = ref(props.module.keyword), results = ref(null)
const info = ref(null), checked = ref(false), draftApplied = ref(false), pending = ref(''), problem = ref(null)
const instruction = ref(''), task = ref(null)
const taskStatus = { queued: '等待读取企微', running: '小聚分析中', ready: '草案待核对', review: '需要人工核对', failed: '分析中断' }
let timer, mounted = false, pollErrors = 0
const preset = props.source?.mapping
const form = reactive({
  url: props.source?.url || '', file_id: props.source?.file_id || '', sheet_id: props.source?.sheet_id || '',
  title: props.source?.title || '', header_row: preset?.header_row || 1,
  columns: [...(preset?.columns || [])], keys: [...(preset?.keys || [])], links: { ...preset?.links }, fixed: { ...preset?.fixed },
})
const builtIn = computed({
  get: () => form.keys.includes('$record'),
  set: value => { form.keys = value ? ['$record'] : [] },
})
const hasTarget = computed(() => !!props.source || !!form.url.trim() || !!form.file_id)
const isExisting = computed(() => {
  const link = props.module.existing_workbook?.original_url
  return !!link && (form.url.trim() === link || form.url.trim().split(/[?#]/)[0] === link)
})
const isRunning = computed(() => ['queued', 'running'].includes(task.value?.status))
const searchTime = computed(() => results.value?.searched_at
  ? new Date(results.value.searched_at).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' })
  : '已完成')
const blockedVehicle = computed(() => !availableRelations.value.vehicle && !!(preset?.links?.vehicle || preset?.fixed?.vehicle))
const canSave = computed(() => props.module.can_manage && (!props.source || props.source.can_manage) &&
  !blockedVehicle.value && checked.value && !pending.value && !isExisting.value && (info.value.mode === 'document' ||
  (form.columns.length > 0 && form.keys.length > 0 && form.keys.length <= 6)))
const resource = () => ({
  url: form.url.trim(), file_id: form.file_id, sheet_id: form.sheet_id, header_row: form.header_row || 1,
})

async function work(action, fn) {
  if (pending.value) return
  pending.value = action
  problem.value = null
  try { await fn() }
  catch (e) { problem.value = e }
  finally { pending.value = '' }
}

function search(cursor = '') {
  if (!keyword.value.trim()) return
  return work('search', async () => {
    results.value = await api.get(endpoint + '/search', { keyword: keyword.value.trim(), kind: kind.value, cursor }, { silent: true })
  })
}

function resetResource() {
  info.value = null
  form.sheet_id = ''
  form.header_row = 1
  form.columns = []
  form.keys = []
  form.links = {}
  form.fixed = {}
  checked.value = false
  draftApplied.value = false
}
function setUrl() {
  form.file_id = ''
  form.title = ''
  resetResource()
}
function choose(item) {
  resetResource()
  form.url = item.url
  form.file_id = item.file_id
  form.title = item.title
  inspect()
}

function inspect() {
  return work('inspect', async () => {
    const next = await api.post(endpoint + '/inspect', { ...resource(), source_id: props.source?.id }, { silent: true })
    const prev = info.value
    info.value = next
    if (!form.title && next.title !== '企业微信资料') form.title = next.title
    if (next.mode === 'table' && !next.sheet_id) {
      checked.value = false
      if (next.tables.length === 1) form.sheet_id = next.tables[0].id
      return
    }
    checked.value = true
    if (next.mode !== 'table') return
    const allowed = new Set(next.columns.filter(col => col.mappable).map(col => col.id))
    const preserved = preset && !prev || prev?.structure === next.structure
    form.columns = preserved ? form.columns.filter(id => allowed.has(id)) : [...allowed]
    if (!preserved) {
      form.keys = next.suggestion.keys.filter(id => id === '$record' || form.columns.includes(id))
      form.links = Object.fromEntries(Object.entries(next.suggestion.links).filter(([, id]) => form.columns.includes(id)))
    } else {
      form.keys = form.keys.filter(id => id === '$record' || allowed.has(id))
      form.links = Object.fromEntries(Object.entries(form.links).filter(([, id]) => form.columns.includes(id)))
    }
    draftApplied.value = false
  })
}

const fixedFields = () => Object.fromEntries(Object.entries(form.fixed).map(([key, val]) => [key, val.trim()])
  .filter(([key, val]) => val && availableRelations.value[key] && !form.links[key]))

function track() {
  clearTimeout(timer)
  if (mounted && isRunning.value) timer = setTimeout(loadAnalysis, 1400)
}

async function loadAnalysis() {
  try {
    const current = await api.get(endpoint + '/analysis', undefined, { silent: true })
    if (!mounted) return
    pollErrors = 0
    if (current && (current.request.source_id || null) === (props.source?.id || null)) task.value = current
    track()
  } catch (e) {
    if (!mounted || !isRunning.value) return
    if (++pollErrors < 3 && e.code !== 40301) track()
    else task.value = { ...task.value, status: 'failed', message: e.message }
  }
}

function startAnalysis() {
  return work('analyze', async () => {
    const next = await api.post(endpoint + '/analysis', {
      ...resource(), source_id: props.source?.id, title: form.title, instruction: instruction.value.trim(), fixed: fixedFields(),
    }, { silent: true })
    if (mounted) {
      pollErrors = 0
      task.value = next
      track()
    }
  })
}

function applyAnalysis() {
  const draft = task.value?.result
  if (!draft?.mapping) return
  const { inspection, mapping } = draft
  const sourceChanged = form.url.trim() !== task.value.request.url || form.file_id !== task.value.request.file_id
  if (!props.source && sourceChanged) {
    form.url = task.value.request.url
    form.file_id = task.value.request.file_id
    form.title = inspection.title
  }
  instruction.value = task.value.request.instruction
  info.value = inspection
  Object.assign(form, { sheet_id: inspection.sheet_id, header_row: inspection.header_row,
    columns: [...mapping.columns], keys: [...mapping.keys], links: { ...mapping.links }, fixed: { ...mapping.fixed } })
  checked.value = true
  draftApplied.value = true
}

function firstValue(id) {
  const row = info.value.sample.find(sample => sample[id] !== null && sample[id] !== undefined && sample[id] !== '')
  return row ? String(row[id]) : '—'
}
function toggleColumn(id, active) {
  form.columns = active ? [...form.columns, id] : form.columns.filter(col => col !== id)
  if (!active) { toggleKey(id, false); setRelation(id, '') }
}
function toggleKey(id, active) {
  form.keys = active ? [...form.keys, id] : form.keys.filter(key => key !== id)
}
function relationOf(id) {
  return Object.entries(form.links).filter(([key]) => availableRelations.value[key]).find(([, value]) => value === id)?.[0] || ''
}
function setRelation(id, role) {
  const old = relationOf(id)
  if (old) delete form.links[old]
  if (role) { form.links[role] = id; delete form.fixed[role] }
}

function save() {
  if (!canSave.value) return
  return work('save', async () => {
    const mapping = {
      structure: info.value.structure, columns: info.value.columns.filter(col => form.columns.includes(col.id)).map(col => col.id),
      keys: form.keys,
      links: Object.fromEntries(Object.entries(form.links).filter(([key])=>availableRelations.value[key])),
      fixed: fixedFields(),
    }
    const saved = props.source
      ? await api.patch(endpoint + '/sources/' + props.source.id + '/mapping',
          { revision: props.source.revision, header_row: form.header_row, mapping }, { silent: true })
      : await api.post(endpoint + '/sources', { ...resource(), title: form.title, mapping }, { silent: true })
    emit('saved', saved)
  })
}
onMounted(() => {
  mounted = true
  loadAnalysis()
  if (props.review && props.source && hasTarget.value) inspect()
})
onBeforeUnmount(() => { mounted = false; clearTimeout(timer) })
</script>

<style scoped>
.mapping-cards { display:grid; grid-template-columns:minmax(0,1fr); gap:8px; min-width:0; }
.mapping-cards > div { border:1px solid var(--jc-line); padding:11px; border-radius:8px; overflow-wrap:anywhere; }
.mapping-cards small,.mapping-cards p { color:#657085; font-size:12px; }
.mapping-cards p { margin:4px 0; }
.mapping-cards .el-checkbox { margin-right:15px; }
.vehicle-note { padding:10px 12px; margin:0; border-radius:8px; background:#edf3fc; color:#284b83; font-size:13px; line-height:1.65; overflow-wrap:anywhere; }
.binding { display: grid; grid-template-columns:minmax(0,1fr); gap: 14px; }
.step { min-width:0; grid-template-columns:minmax(0,1fr); padding: 15px; border-radius: 10px; border: 1px solid var(--jc-line); display: grid; gap: 10px; }
.step-title { font-size: 15px; font-weight: 650; color: var(--jc-ink); }
.search-controls { display: grid; grid-template-columns: 106px minmax(0, 1fr) auto; gap: 8px; }
.search-results { display: grid; gap: 4px; max-height: 190px; overflow-y: auto; }
.search-result { display: flex; gap: 7px; align-items: center; }
.search-result > button {
  color: var(--jc-ink); border: 1px solid var(--jc-line-2); background: var(--jc-surface); cursor: pointer;
  display: flex; flex: 1; min-width: 0; align-items: center; justify-content: space-between;
  gap: 10px; text-align: left; padding: 8px 10px; border-radius: 6px;
}
.search-result > button span { overflow-wrap: anywhere; }
.search-results small, .subtle, .column-id { color: var(--jc-ink-3); font-size: 12px; }
.search-results :is(button:hover, .chosen) { border-color: var(--jc-brand); background: var(--jc-brand-50); }
.field-label { display: grid; gap: 5px; color: var(--jc-ink-2); font-size: 13px; }
.table-controls { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 10px; align-items: end; }
.mapping-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
.agent-step { border-color: var(--jc-line); background: var(--jc-surface-2); }
.agent-trace { display: grid; gap: 8px; padding-top: 8px; border-top: 1px solid var(--jc-line); }
.trace-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; color: var(--jc-ink); }
.agent-trace ol { display: grid; gap: 8px; list-style: none; margin: 0; padding: 0; }
.agent-trace ol li { display: grid; grid-template-columns: 8px minmax(0, 1fr); gap: 9px; align-items: baseline; }
.agent-trace ol small { display: block; color: var(--jc-ink-3); line-height: 1.4; }
.trace-dot { width: 7px; height: 7px; border-radius: 50%; background: #598875; }
.trace-review .trace-dot { background: #a26326; }
.trace-running .trace-dot { background: var(--jc-brand); animation: pulse 1.2s ease-in-out infinite alternate; }
.agent-counts { display: flex; gap: 16px; flex-wrap: wrap; font-variant-numeric: tabular-nums; }
.agent-issues { padding-left: 18px; margin: 0; font-size: 12px; color: #865016; }
.agent-trace > .el-button { justify-self: start; }
@keyframes pulse { to { opacity: .25; } }
@media (prefers-reduced-motion: reduce) { .trace-running .trace-dot { animation: none; } }
.subtle { line-height: 1.55; margin: 3px 0; }
.column-id { margin-left: 6px; }
.fixed-links summary { cursor: pointer; color: var(--jc-brand); }
.fixed-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 10px; margin-top: 12px; }
.text-sample { max-height: 170px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; margin: 0; }
@media (max-width: 500px) {
  .step { padding: 10px; }
  .search-controls { grid-template-columns: 90px minmax(0, 1fr) auto; gap: 5px; }
  .table-controls { grid-template-columns: minmax(0, 1fr) auto; }
  .mapping-heading { flex-direction: column; gap: 7px; }
}
</style>
