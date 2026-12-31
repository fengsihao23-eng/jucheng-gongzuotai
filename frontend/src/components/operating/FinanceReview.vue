<template>
  <div class="review">
    <header class="review-header">
      <div><h3>{{ report.project.name }}</h3><p>{{ report.year }} 年 · 逐月核对，金额单位为元</p></div>
      <el-button :disabled="locked" @click="importing = !importing">{{ importing ? '返回逐月核对' : '导入工资社保与税费' }}</el-button>
    </header>
    <FinanceUpload v-if="importing" :report="report" :params="params" :catalog="catalog"
      @busy="value => emit('busy', uploadBusy = value)" @saved="emit('saved')" />
    <template v-else>
      <nav aria-label="核对月份">
        <button v-for="(entry, i) in report.reconciliation" :key="i" :aria-pressed="month === i + 1"
          :disabled="locked" @click="emit('update:month', i + 1)">
          {{ i + 1 }} 月<small :class="{ checked: entry.revision && !entry.stale, stale: entry.stale }">{{ status(entry) }}</small>
        </button>
      </nav>
      <el-alert v-if="info.stale" title="来源金额或期初余额已变动，原核对差额已保留，请重新核实。" type="warning" :closable="false" />
      <p v-if="info.equipment_basis?.length" class="checked">本月设备成本由 {{ info.equipment_basis.length }} 条企微付款审批补充，可在“数据管理”按设备科目核对原单。</p>
      <div class="metrics" aria-live="polite">
        <div><span>本月已收</span><b>{{ show(value('received')) }}</b></div>
        <div><span>本月支出</span><b>{{ show(expense) }}</b></div>
        <div><span>月末未收</span><b>{{ show(balance) }}</b></div>
        <div><span>核对后利润</span><b :class="{ loss: profit < 0 }">{{ show(profit) }}</b></div>
      </div>
      <div class="sheets">
        <section v-for="group in groups" :key="group.title">
          <h4>{{ group.title }}</h4>
          <div class="line head"><span>科目</span><span>来源金额</span><span>核对后金额</span><span>差额</span></div>
          <div v-for="key in group.keys" :key="key" class="line" :class="{ changed: touched(key) }">
            <label :for="'verify-' + key">{{ label(key) }}</label>
            <span>{{ yuanAmount(info.source[key]) }}</span>
            <el-input :id="'verify-' + key" v-model="draft[key]" :aria-label="label(key) + '核对后金额'"
              :disabled="saving || !writable(key)" inputmode="decimal" placeholder="未填写" :class="{ invalid: !valid(key) }" />
            <span :class="{ diff: adjustment(key) }">{{ valid(key) ? signed(adjustment(key)) : '格式有误' }}</span>
          </div>
        </section>
      </div>
      <p>招待费分三项核对，经营分析表合并显示。合同金额和已开票金额不重复计入已收。</p>
      <section class="profit-block">
        <div><h4>利润核对</h4><p>按实收减支出计算为 {{ show(calculated) }} 元，另计利润调整 {{ signed(profit - calculated) }} 元。</p></div>
        <div class="profit-actions">
          <label for="verify-profit">核对后利润</label>
          <el-input id="verify-profit" aria-label="核对后利润" inputmode="decimal" :disabled="saving || !writable('profit')"
            :model-value="profitText" @input="v => override = v" :class="{ invalid: !isNumber(profitText) }" />
          <el-button link type="primary" :disabled="saving || !writable('profit')" @click="override = null">按收支重算</el-button>
        </div>
      </section>
      <div class="save-bar">
        <el-input v-model="note" :disabled="saving" placeholder="调整时请填写原因，金额无误可直接确认" aria-label="核对说明" maxlength="300" clearable />
        <el-button :disabled="saving" @click="restoreSource">恢复来源金额</el-button>
        <el-button :disabled="!dirty || saving" @click="reset">撤销修改</el-button>
        <el-button type="primary" :loading="saving" :disabled="!canSave" @click="save">保存 {{ month }} 月核对</el-button>
      </div>
      <p v-if="invalid" class="stale">请输入有效金额，最多两位小数。填写 0 可确认零金额。</p>
      <p v-else-if="edited && !note.trim()" class="stale">请填写本次调整的原因后再保存。</p>
      <p v-else>核对差额仅作用于本项目经营报表。后续新增的收支会继续累计，原始凭证和周利润表保持原值。</p>
      <details v-if="info.history.length" class="log" open>
        <summary>核对记录 · {{ info.history.length }} 次</summary>
        <div v-for="entry in info.history" :key="entry.revision">
          <b>{{ entry.author }}</b> · {{ datetime(entry.at) }} · {{ entry.note }}
          <p>相对来源的差额　{{ historyText(entry) }}</p>
        </div>
      </details>
    </template>
  </div>
</template>
<script setup>
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { yuanAmount, datetime } from '@/utils/format'
import FinanceUpload from './FinanceUpload.vue'

const props = defineProps({ report: Object, catalog: Object, params: Object, month: Number })
const emit = defineEmits(['busy', 'saved', 'update:month', 'dirty'])
const groups = [
  { title: '收入与成本', keys: ['contract', 'invoiced', 'received', 'equipment', 'other_cost', 'payroll', 'tax'] },
  { title: '项目费用', keys: ['traffic', 'meals', 'courier', 'project_expense', 'entertainment', 'tea_wine', 'bonus'] },
]
const keys = groups.flatMap(group => group.keys)
const info = computed(() => props.report.reconciliation[props.month - 1])
const draft = ref({}), note = ref(''), override = ref(undefined), importing = ref(false)
const saving = ref(false), uploadBusy = ref(false)
const label = key => ({ profit: '利润调整', entertainment: '其他招待费', tea_wine: '茶叶、酒等', project_expense: '项目费用' }[key] || props.catalog.metrics[key])
const status = entry => entry.stale ? '需复核' : entry.revision ? '已核对' : '待核对'
const writable = key => props.catalog.writable.includes(key === 'profit' ? 'received' : key)
const isNumber = text => /^-?\d{1,12}(\.\d{1,2})?$/.test(String(text).trim())
const cents = v => Math.round((Number(v) || 0) * 100)
const amount = n => (n / 100).toFixed(2)
const show = n => yuanAmount(n / 100)
const signed = n => (n > 0 ? '+' : '') + show(n)
const source = key => cents(info.value.source[key])
const initial = key => source(key) + cents(info.value.adjustments[key])
const absent = key => info.value.source[key] == null && !(key in info.value.adjustments)
const value = key => cents(draft.value[key])
const valid = key => isNumber(draft.value[key]) || (draft.value[key] === '' && info.value.source[key] == null)
const adjustment = key => value(key) - source(key)
const touched = key => value(key) !== initial(key) || (draft.value[key] === '') !== absent(key)
const expense = computed(() => keys.slice(3).reduce((sum, key) => sum + value(key), 0))
const balance = computed(() => cents(info.value.opening) + value('invoiced') - value('received'))
const calculated = computed(() => value('received') - expense.value)
const profitText = computed(() => override.value ?? amount(calculated.value + (override.value === null ? 0 : cents(info.value.adjustments.profit))))
const profit = computed(() => cents(profitText.value))
const invalid = computed(() => !isNumber(profitText.value) || keys.some(k => !valid(k)))
const edited = computed(() => keys.some(touched) || profit.value - calculated.value !== cents(info.value.adjustments.profit))
const dirty = computed(() => edited.value || !!note.value.trim() || invalid.value)
const locked = computed(() => saving.value || dirty.value || uploadBusy.value)
const canSave = computed(() => !invalid.value && (!edited.value || !!note.value.trim()))
function historyText(entry) {
  return Object.entries(entry.adjustments).map(([k, v]) => label(k) + ' ' + signed(cents(v))).join('、') || '无调整'
}
function reset() {
  draft.value = Object.fromEntries(keys.map(k => [k, absent(k) ? '' : amount(initial(k))]))
  override.value = undefined
  note.value = ''
}
function restoreSource() {
  for (const key of keys) if (writable(key)) draft.value[key] = info.value.source[key] == null ? '' : amount(source(key))
  if (writable('profit')) override.value = null
}
watch(info, reset, { immediate: true })
watch(dirty, flag => emit('dirty', flag))
async function save() {
  if (saving.value || !canSave.value) return
  const amounts = {}
  for (const key of keys) if (touched(key) && writable(key)) amounts[key] = draft.value[key] === '' ? null : amount(value(key))
  if (override.value !== undefined && writable('profit')) amounts.profit = override.value === null ? null : amount(profit.value)
  saving.value = true
  emit('busy', true)
  try {
    const result = await api.post('/reports/profit/operating/reconcile', {
      month: props.month, revision: info.value.revision, source_hash: info.value.source_hash,
      amounts, note: note.value.trim() || '核对无误',
    }, { params: props.params })
    ElMessage.success(result.period + ' 财务核对已保存')
    emit('dirty', false)
    emit('saved')
  } catch { /* 保留本次编辑，接口提示错误。 */ }
  finally { saving.value = false; emit('busy', false) }
}
</script>
<style scoped>
.review { display: grid; gap: 12px; padding: 2px 3px 16px; font-variant-numeric: tabular-nums; }
.review-header, .profit-block, .profit-actions, .save-bar { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.review-header, .profit-block { justify-content: space-between; }
h3, h4, p { margin: 0; }
h3 { font-size: 17px; }
h4 { font-size: 14px; }
p { font-size: 12px; color: var(--jc-ink-3); line-height: 1.6; }
nav { display: grid; grid-template-columns: repeat(12,minmax(0,1fr)); gap: 6px; }
nav button { color: var(--jc-ink); font: inherit; cursor: pointer; border: 1px solid var(--jc-line); border-radius: 7px; padding: 7px 2px; background: white; }
nav button[aria-pressed=true] { background: var(--jc-brand-50); color: var(--jc-brand); border-color: var(--jc-brand); font-weight: 600; }
nav button:disabled { cursor: default; }
small { display: block; font-size: 11px; color: var(--jc-ink-3); }
.checked { color: var(--jc-up); }
.stale, .diff { color: var(--jc-warn); }
.metrics { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: 10px; }
.metrics div { display: grid; gap: 3px; background: var(--jc-surface-2); border-radius: 8px; padding: 12px 16px; }
.metrics div:last-child, .profit-block { background: #edf2fb; color: var(--jc-brand); }
.metrics span { font-size: 12px; color: var(--jc-ink-2); }
.metrics b { font-size: 20px; overflow-wrap: anywhere; }
.loss { color: var(--jc-down); }
.sheets { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 14px; }
.sheets section { border: 1px solid var(--jc-line); border-radius: 9px; overflow: hidden; }
.sheets h4 { margin: 12px 14px 7px; }
.line { display: grid; grid-template-columns: 1fr 1.2fr 1.45fr 1fr; align-items: center; gap: 9px; padding: 5px 12px; font-size: 13px; text-align: right; border-top: 1px solid var(--jc-line-2); overflow-wrap: anywhere; }
.line > :first-child { text-align: left; }
.head { font-size: 12px; color: var(--jc-ink-3); background: var(--jc-surface-2); }
.changed { background: #f9f6eb; }
.review :deep(.el-input__inner) { text-align: right; font-variant-numeric: tabular-nums; }
.invalid :deep(.el-input__wrapper) { box-shadow: 0 0 0 1px var(--jc-down) inset; }
.profit-block { padding: 12px 16px; border-radius: 8px; }
.profit-actions .el-input { width: 155px; }
.save-bar { position: sticky; bottom: 0; background: white; padding-block: 9px; border-top: 1px solid var(--jc-line); z-index: 2; }
.save-bar .el-input { flex: 1; min-width: 200px; }
.save-bar :deep(.el-input__inner) { text-align: left; }
.save-bar .el-button { margin: 0; }
.log { font-size: 13px; border: 1px solid var(--jc-line); padding: 12px; border-radius: 8px; overflow-wrap: anywhere; }
.log summary { cursor: pointer; font-weight: 600; }
.log div { border-top: 1px solid var(--jc-line-2); padding-top: 7px; margin-top: 7px; }
@media (max-width: 1040px) {
  .sheets { grid-template-columns: minmax(0, 1fr); }
  nav { grid-template-columns: repeat(6,minmax(0,1fr)); }
}
@media (max-width: 620px) {
  .metrics { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .metrics div { padding: 8px; }
  .metrics b { font-size: 16px; }
  .line { grid-template-columns: 1fr 1fr 1.38fr .85fr; gap: 4px; padding: 6px 4px; font-size: 11px; }
  .review :deep(.el-input__wrapper) { padding-inline: 5px; }
  .save-bar { position: static; gap: 6px; }
  .save-bar .el-button { padding-inline: 8px; font-size: 12px; }
}
</style>
