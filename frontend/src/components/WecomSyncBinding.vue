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
          <button v-for="item in results.items" :key="item.url || item.file_id" type="button"
                  :class="{ chosen: item.url ? item.url === form.url : item.file_id === form.file_id }" @click="choose(item)">
            <span>{{ item.title }}</span><small>{{ types[item.kind] || item.kind }}</small>
          </button>
          <div v-if="!results.items.length" class="jc-muted">未找到可读取的资料</div>
          <p v-if="results.skipped" class="subtle">当前结果另有 {{ results.skipped }} 项类型暂不可读取。</p>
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
      </section>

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
          <el-button :icon="MagicStick" :loading="pending === 'ai'" @click="inspect(true)">AI 辅助对列</el-button>
        </div>
        <template v-if="info.mode === 'table'">
          <p v-if="aiUsed" class="subtle">{{ info.suggestion.method }}已填入可用选项，请核对。AI 只接收表头名称。</p>
          <el-checkbox v-if="info.kind === 'smartsheet'" v-model="builtIn">以企业微信记录 ID 作为唯一标识</el-checkbox>
          <el-table :data="info.columns" max-height="350" size="small" class="mapping-table">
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
                  <el-option v-for="[key, label] in Object.entries(module.relations)" :key="key" :label="label" :value="key" />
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
        <details class="fixed-links">
          <summary>设置整份资料的固定关联</summary>
          <div class="fixed-grid">
            <label v-for="[key, label] in Object.entries(module.relations)" :key="key" class="field-label">
              {{ label }}
              <el-input v-model="form.fixed[key]" maxlength="64" :disabled="!!form.links[key]" />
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
import { computed, reactive, ref } from 'vue'
import { MagicStick } from '@element-plus/icons-vue'
import api from '@/api/client'

const props = defineProps({ module: { type: Object, required: true }, source: Object })
const emit = defineEmits(['close', 'saved'])
const endpoint = '/wecom-sync/modules/' + props.module.key
const types = { sheet: '在线表格', smartsheet: '智能表格', smartpage: '智能文档', doc: '在线文档', file: '微盘文件' }
const kind = ref('doc'), keyword = ref(props.module.keyword), results = ref(null)
const info = ref(null), checked = ref(false), aiUsed = ref(false), pending = ref(''), problem = ref(null)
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
const canSave = computed(() => checked.value && !pending.value && (info.value.mode === 'document' ||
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
  aiUsed.value = false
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

function inspect(useAi = false) {
  return work(useAi ? 'ai' : 'inspect', async () => {
    const next = await api.post(endpoint + '/inspect', { ...resource(), use_ai: useAi }, { silent: true })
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
    if (useAi || !preserved) {
      form.keys = next.suggestion.keys.filter(id => id === '$record' || form.columns.includes(id))
      form.links = Object.fromEntries(Object.entries(next.suggestion.links).filter(([, id]) => form.columns.includes(id)))
    } else {
      form.keys = form.keys.filter(id => id === '$record' || allowed.has(id))
      form.links = Object.fromEntries(Object.entries(form.links).filter(([, id]) => form.columns.includes(id)))
    }
    aiUsed.value = useAi
  })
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
  return Object.entries(form.links).find(([, value]) => value === id)?.[0] || ''
}
function setRelation(id, role) {
  const old = relationOf(id)
  if (old) delete form.links[old]
  if (role) { form.links[role] = id; delete form.fixed[role] }
}

function save() {
  return work('save', async () => {
    const mapping = {
      structure: info.value.structure, columns: info.value.columns.filter(col => form.columns.includes(col.id)).map(col => col.id),
      keys: form.keys, links: form.links, fixed: Object.fromEntries(Object.entries(form.fixed).map(([key, val]) => [key, val.trim()])
        .filter(([key, val]) => val && !form.links[key])),
    }
    const saved = props.source
      ? await api.patch(endpoint + '/sources/' + props.source.id + '/mapping',
          { revision: props.source.revision, header_row: form.header_row, mapping }, { silent: true })
      : await api.post(endpoint + '/sources', { ...resource(), title: form.title, mapping }, { silent: true })
    emit('saved', saved)
  })
}
</script>

<style scoped>
.binding { display: grid; gap: 14px; }
.step { padding: 15px; border-radius: 10px; border: 1px solid var(--jc-line); display: grid; gap: 10px; }
.step-title { font-size: 15px; font-weight: 650; color: var(--jc-ink); }
.search-controls { display: grid; grid-template-columns: 106px minmax(0, 1fr) auto; gap: 8px; }
.search-results { display: grid; gap: 4px; max-height: 190px; overflow-y: auto; }
.search-results button {
  color: var(--jc-ink); border: 1px solid var(--jc-line-2); background: var(--jc-surface); cursor: pointer;
  display: flex; align-items: center; justify-content: space-between; gap: 10px; text-align: left; padding: 8px 10px; border-radius: 6px;
}
.search-results small, .subtle, .column-id { color: var(--jc-ink-3); font-size: 12px; }
.search-results :is(button:hover, .chosen) { border-color: var(--jc-brand); background: var(--jc-brand-50); }
.field-label { display: grid; gap: 5px; color: var(--jc-ink-2); font-size: 13px; }
.table-controls { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 10px; align-items: end; }
.mapping-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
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
