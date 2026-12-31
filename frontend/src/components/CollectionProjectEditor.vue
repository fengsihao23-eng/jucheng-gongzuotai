<template>
  <el-dialog :model-value="true" title="修改项目数据" width="min(660px, calc(100vw - 24px))"
    top="5vh" append-to-body :close-on-click-modal="false" :close-on-press-escape="!saving"
    :show-close="!saving" @update:model-value="close">
    <div class="project-editor">
      <div class="source">
        <span>{{ row.sheet_name }} · 第 {{ row.row }} 行</span>
        <span v-if="row.edited_fields?.length">已在工作台修改</span>
      </div>
      <el-alert v-if="row.source_changed" type="warning" :closable="false" show-icon
        title="企微原表有更新，请核对下方标出的原表值。" />
      <p class="scope">保存后更新工作台回款和业绩统计，保留跟进历史。企微原表和实际到账流水保持不变。</p>
      <el-form label-position="top" :disabled="saving || stale" @submit.prevent="submit">
        <div class="fields">
          <el-form-item label="合同名称" class="wide">
            <el-input v-model="draft.name" :disabled="restoring" maxlength="500" aria-label="合同名称" />
          </el-form-item>
          <el-form-item label="客户">
            <el-input v-model="draft.customer" :disabled="restoring" maxlength="300" aria-label="客户" />
          </el-form-item>
          <el-form-item label="签订日期">
            <el-date-picker v-model="draft.date_value" :disabled="restoring" type="date" value-format="YYYY-MM-DD"
              aria-label="签订日期" :clearable="false" :placeholder="row.date || '选择日期'" />
          </el-form-item>
          <el-form-item v-if="canEditRegion" label="区域">
            <el-select v-model="draft.region" :disabled="restoring" aria-label="区域" filterable allow-create
              default-first-option placeholder="选择或输入区域">
              <el-option v-for="region in regions" :key="region" :value="region" :label="region" />
            </el-select>
          </el-form-item>
          <el-form-item label="负责人" :class="{ wide: !canEditRegion }">
            <el-select v-if="row.edit.can_reassign" v-model="draft.owner" :disabled="restoring" aria-label="负责人"
              filterable allow-create default-first-option placeholder="选择负责人，或填写员工姓名或企业账号">
              <el-option v-for="name in owners" :key="name" :value="name" :label="name" />
            </el-select>
            <el-input v-else :model-value="draft.owner" disabled aria-label="负责人" />
          </el-form-item>
        </div>
        <div class="figures">
          <el-form-item v-for="field in moneyKeys" :key="field" :label="labels[field] + '（元）'">
            <el-input v-model="draft[field]" :aria-label="labels[field]" inputmode="decimal" maxlength="19"
              :placeholder="row[field + '_text'] || '未填写'" :disabled="restoring || locked.includes(field)"
              @input="balance(field)" />
          </el-form-item>
        </div>
        <p class="money-note">{{ moneyNote }}</p>
        <el-form-item label="备注">
          <el-input v-model="draft.note" :disabled="restoring" type="textarea" :rows="2" maxlength="2000" resize="vertical" aria-label="备注" />
        </el-form-item>
        <div v-if="originals.length" class="originals">
          <div v-for="[field, value] in originals" :key="field">{{ labels[field] }}原表值　{{ value ?? '未填写' }}</div>
          <el-checkbox v-if="row.edit.can_restore" v-model="restoring" @change="toggleRestore">
            恢复以上字段的最新原表值
          </el-checkbox>
        </div>
        <el-form-item class="password" label="操作密码">
          <el-input v-model="password" ref="passwordInput" type="password" autocomplete="off" maxlength="128"
            aria-label="操作密码" placeholder="请输入系统管理中的删除密码" show-password @keyup.enter="submit" />
        </el-form-item>
        <div v-if="error" class="error" role="alert">{{ error }}</div>
      </el-form>
    </div>
    <template #footer>
      <div class="editor-footer">
        <span>{{ restoring ? '将恢复原表值' : '已修改 ' + Object.keys(changes).length + ' 项' }}</span>
        <el-button :disabled="saving" @click="close">取消</el-button>
        <el-button v-if="stale" type="primary" @click="close(); emit('refresh')">刷新清单</el-button>
        <el-button v-else type="primary" :loading="saving" :disabled="!restoring && !Object.keys(changes).length"
          @click="submit">{{ restoring ? '确认恢复' : '保存修改' }}</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, nextTick, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'

const props = defineProps({
  row: { type: Object, required: true }, revision: String, owners: Array, regions: Array,
  view: { type: String, default: 'collections', validator: value => ['collections', 'contracts'].includes(value) },
})
const canEditRegion = props.view === 'contracts' && props.row.edit.can_edit_region
const emit = defineEmits(['close', 'refresh'])
const labels = { name: '合同名称', customer: '客户', date_value: '签订日期', owner: '负责人',
  amount: '合同金额', received: '已收金额', outstanding: '未收金额', note: '备注' }
if (canEditRegion) labels.region = '区域'
const moneyKeys = ['amount', 'received', 'outstanding']
const locked = props.row.edit.locked_amounts
const originals = Object.entries(props.row.edit.originals || {})
const initial = Object.fromEntries(Object.keys(labels).map(k => [k, String(props.row[k] ?? '')]))
const draft = reactive({ ...initial })
const changes = computed(() => Object.fromEntries(Object.keys(initial)
  .filter(k => draft[k] !== initial[k]).map(k => [k, String(draft[k] ?? '').trim()])))
const password = ref(''), passwordInput = ref(null), error = ref('')
const saving = ref(false), stale = ref(false), restoring = ref(false)
const moneyNote = computed(() => {
  if (locked.length) return '合并金额或已按核对规则排除的金额为只读，避免重复统计。'
  if (props.view === 'collections' && draft.outstanding && units(draft.outstanding) === BigInt(0)) return '未收为零后，项目移出未收清单，可在「已修改（含结清）」中查看。'
  return '修改已收或未收金额时，另一项会按合同金额自动计算。'
})
function toggleRestore(value) {
  Object.assign(draft, initial)
  if (value) for (const [field, original] of originals) draft[field] = String(original ?? '')
  error.value = ''
}

// Match the server's six decimal places without floating-point rounding.
function units(value) {
  if (!/^[0-9]{1,12}(?:\.[0-9]{1,6})?$/.test(value)) return null
  const [integer, decimal = ''] = value.split('.')
  return BigInt(integer + decimal.padEnd(6, '0'))
}
function balance(field) {
  if (locked.length) return
  const other = field === 'outstanding' ? 'received' : 'outstanding'
  const total = units(draft.amount)
  let part = units(other === 'received' ? draft.outstanding : draft.received)
  if (field === 'amount' && !draft.received && initial.amount && units(initial.amount) === units(initial.outstanding)) {
    part = BigInt(0)
  }
  if (total === null || part === null || total < part) return
  const digits = String(total - part).padStart(7, '0')
  const fraction = digits.slice(-6).replace(/0+$/, '').padEnd(2, '0')
  draft[other] = digits.slice(0, -6) + '.' + fraction
}
function close() {
  if (!saving.value) { password.value = ''; emit('close') }
}
async function submit() {
  if (saving.value || stale.value || (!restoring.value && !Object.keys(changes.value).length)) return
  if (!password.value.trim()) {
    error.value = '请输入操作密码'
    passwordInput.value?.focus()
    return
  }
  error.value = ''
  saving.value = true
  try {
    const row = props.row
    const url = '/business-workbook/' + props.view + '/items/' + encodeURIComponent(row.sheet_id) + '/' + row.row + '/correction'
    await api.put(url, { revision: props.revision, edit_token: row.edit.token,
      changes: restoring.value ? {} : changes.value, restore: restoring.value, password: password.value }, { silent: true })
    emit('close')
    emit('refresh')
    announceBusinessChange()
    ElMessage.success(restoring.value ? '已恢复原表值' : '项目数据已修改')
  } catch (e) {
    error.value = e.message || '保存失败，请重试'
    stale.value = [40301, 40401, 40901].includes(e.code)
    if (!stale.value) nextTick(() => passwordInput.value?.focus())
  } finally {
    password.value = ''
    saving.value = false
  }
}
</script>

<style scoped>
.project-editor { max-height: 70vh; overflow: auto; padding: 0 5px 2px 1px; }
.source, .editor-footer { display: flex; align-items: center; gap: 8px; }
.source { flex-wrap: wrap; justify-content: space-between; font-size: 13px; color: var(--jc-brand); }
.scope, .money-note, .originals { color: var(--jc-ink-3); font-size: 13px; line-height: 1.6; }
.scope { margin: 6px 0 15px; }
.fields, .figures { display: grid; gap: 0 14px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.figures { grid-template-columns: repeat(3, minmax(0, 1fr)); }
.wide { grid-column: 1 / -1; }
.project-editor :deep(.el-form-item) { margin-bottom: 13px; }
.project-editor :deep(.el-form-item__label) { margin-bottom: 5px; color: var(--jc-ink); }
.project-editor :deep(.el-date-editor) { width: 100%; }
.money-note { margin: -4px 0 13px; }
.originals { background: var(--jc-bg-2); border-radius: 6px; padding: 8px 12px; margin-bottom: 12px; overflow-wrap: anywhere; }
.password { padding-top: 12px; border-top: 1px solid var(--jc-line); }
.error { color: var(--jc-down); font-size: 13px; }
.editor-footer span { color: var(--jc-ink-3); margin-right: auto; font-size: 13px; }
.editor-footer :deep(.el-button + .el-button) { margin-left: 0; }
@media (max-width: 540px) {
  .fields, .figures { grid-template-columns: 1fr; }
  .project-editor { max-height: 66dvh; }
}
</style>
