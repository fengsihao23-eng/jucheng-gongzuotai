<template>
  <section class="correction" aria-label="修改导入资料" data-audit-private>
    <div class="title">
      <strong>{{ step.title || '补充资料' }}</strong>
      <span>{{ changes.length ? '已修改 ' + changes.length + ' 处' : '重新核对不会写入台账' }}</span>
    </div>
    <fieldset :disabled="busy">
      <details v-if="columns.length" :open="!rows.length || !!step.stats?.missing_required_fields?.length">
        <summary>调整列对应关系{{ mappingChanged ? ' · 已调整' : '' }}</summary>
        <p v-if="step.changed_cells">已补充过行内容。需要重排列对应关系时，请重新整理原件。</p>
        <p v-else-if="changes.length">已修改行内容，先重新核对后再调整列对应关系。</p>
        <label v-for="col in columns" :key="col.col" class="pair">
          <span>{{ col.header || '第 ' + (Number(col.col) + 1) + ' 列' }}{{ col.unit ? '（' + col.unit + '）' : '' }}</span>
          <select v-model="mapping[col.col]" :aria-label="'原列 ' + col.header" :disabled="!!changes.length || !!step.changed_cells">
            <option value="">未对应</option>
            <option v-for="field in fields" :key="field.key" :value="field.key">{{ field.label }}</option>
          </select>
        </label>
      </details>
      <p v-if="mappingChanged" class="attention">请重新核对列对应关系后再修改行内容。</p>
      <template v-else-if="rows.length">
        <div class="line-picker">
          <select v-model="index" aria-label="选择源表行">
            <option v-for="(row, i) in rows" :key="row._row" :value="i">
              第 {{ row._row }} 行{{ problems(row).length ? ' · 待核对' : '' }}{{ changedRows.has(row._row) ? ' · 已改' : '' }}
            </option>
          </select>
          <button type="button" :disabled="!index" @click="index--">上一行</button>
          <button type="button" :disabled="index >= rows.length - 1" @click="index++">下一行</button>
        </div>
        <p v-if="step.review_truncated">当前显示前 500 条待核对记录。修改后请继续核对剩余记录。</p>
        <p v-if="problems(row).length" class="attention" role="status">{{ problems(row).join('，') }}</p>
        <div class="fields">
          <label v-for="field in fields" :key="field.key" :class="{ changed: isChanged(row, field) }">
            <span>{{ field.label }}{{ field.type === 'money' ? '（元）' : '' }}<b v-if="field.required"> *</b></span>
            <select v-if="choices(field)" :value="value(row, field)" :aria-label="field.label"
                    @change="update(row, field, $event.target.value)">
              <option value="">请选择</option>
              <option v-for="(name,key) in choices(field)" :value="key" :key="key">{{ name }}</option>
            </select>
            <input v-else :type="field.type === 'date' ? 'date' : 'text'" :aria-label="field.label"
                   :inputmode="field.type === 'money' ? 'decimal' : undefined" autocomplete="off" maxlength="1000"
                   :placeholder="field.type === 'user' ? '填写可核对的姓名' : ''"
                   :value="value(row, field)" @input="update(row, field, $event.target.value)" />
            <small v-if="isChanged(row, field)">修改前 {{ original(row, field) || '空白' }}</small>
            <small v-else-if="showRaw(row, field)">原表 {{ row._raw[field.key] }}<span v-if="unit(field)">（列单位 {{ unit(field) }}）</span></small>
          </label>
        </div>
      </template>
      <p v-if="warning" role="alert" class="attention">{{ warning }}</p>
    </fieldset>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { BUSINESS_LINES, OPP_STAGES } from '@/utils/format'

const props = defineProps({ step: { type: Object, required: true }, columns: { type: Array, default: () => [] }, busy: Boolean })
const fields = computed(() => props.step.editable_fields || [])
const columns = computed(() => (props.columns.length ? props.columns : props.step.columns || []).filter(c => Number.isInteger(c.col)))
const problems = row => [...(row._issues || []), ...(row._warnings || [])]
const rows = computed(() => {
  const unique = new Map()
  for (const row of [...(props.step.review_rows || []), ...(props.step.preview || [])]) {
    if (Number.isInteger(row._row) && !unique.has(row._row)) unique.set(row._row, row)
  }
  return [...unique.values()].sort((a,b) => Number(!!problems(b).length) - Number(!!problems(a).length))
})
const index = ref(0)
const row = computed(() => rows.value[index.value])
const initial = Object.fromEntries(columns.value.map(c => [c.col, c.field || '']))
const mapping = ref({ ...initial })
const mappingChanged = computed(() => columns.value.some(c => mapping.value[c.col] !== initial[c.col]))
const edits = ref(new Map())
const changes = computed(() => [...edits.value.values()])
const changedRows = computed(() => new Set(changes.value.map(edit => edit.row)))
const key = (row, field) => row._row + ':' + field.key
const choices = field => field.options?.length ? Object.fromEntries(field.options.map(o => [o.value, o.label])) :
  field.type === 'business_line' ? BUSINESS_LINES : field.type === 'stage' ? OPP_STAGES : null
const original = (row, field) => String(row[field.key] ?? '')
const unit = field => columns.value.find(col => col.field === field.key)?.unit || ''
const showRaw = (row, field) => row._raw?.[field.key] != null && String(row._raw[field.key]) !== original(row, field)
const value = (row, field) => edits.value.get(key(row, field))?.value ?? original(row, field)
const isChanged = (row, field) => edits.value.has(key(row, field))
function update(row, field, v) {
  if (v === original(row, field)) edits.value.delete(key(row, field))
  else edits.value.set(key(row, field), { row: row._row, field: field.key, value: v })
}
const warning = computed(() => {
  if (changes.value.length > 1000) return '每次最多补充 1000 个值，请分次重新核对。'
  if (mappingChanged.value) {
    const values = Object.values(mapping.value).filter(Boolean)
    if (values.length !== new Set(values).size) return '同一个字段只能对应一列，请检查重复选择。'
    if (!values.length) return '请至少选择一个要导入的字段。'
  }
  return ''
})
const dirty = computed(() => mappingChanged.value || !!changes.value.length)
function payload() {
  if (!dirty.value || warning.value) return null
  return mappingChanged.value ? { mapping: { ...mapping.value } } : { changes: changes.value.map(c => ({ ...c })) }
}
defineExpose({ dirty, warning, payload })
</script>

<style scoped>
.correction { padding: 15px; margin-top: 14px; border-radius: 12px; border: 1px solid var(--jc-brand-100); background: var(--jc-brand-50); }
fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
.title, .line-picker { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.title { justify-content: space-between; margin-bottom: 10px; }
.title span, small, p { color: var(--jc-ink-2); font-size: 12px; }
details { padding: 6px 0; border-bottom: 1px solid var(--jc-brand-100); }
summary { cursor: pointer; font-size: 13px; color: var(--jc-brand); }
.line-picker { margin: 14px 0 10px; }
.line-picker select { flex: 1 1 145px; min-width: 0; width: auto; }
button { cursor: pointer; padding: 8px 6px; font: inherit; color: var(--jc-brand); background: transparent; border: 0; }
button:disabled { cursor: default; opacity: .45; }
.fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(205px, 100%), 1fr)); gap: 11px; }
label { display: flex; min-width: 0; flex-direction: column; gap: 4px; font-size: 13px; overflow-wrap: anywhere; }
label.pair { flex-direction: row; align-items: center; justify-content: space-between; gap: 12px; margin: 8px 0; }
.pair span { flex: 1; }
label.pair select { width: 54%; }
input, select { font: inherit; font-size: 14px; width: 100%; min-width: 0; border: 1px solid #cfd7e6; color: var(--jc-ink); background: white; border-radius: 7px; min-height: 35px; padding: 5px 8px; }
input:focus, select:focus { outline: 2px solid #88a3dc; }
.attention, b { color: #8b4e10; line-height: 1.65; }
.changed input, .changed select { border-color: var(--jc-brand); }
@media(max-width:560px) {
  .correction { padding: 10px; }
  input, select { font-size: 16px; min-height: 40px; }
  .line-picker { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 2px; }
  .line-picker select { padding-inline: 4px; font-size: 13px; }
  .line-picker button { font-size: 12px; padding: 6px 3px; }
}
</style>
