<template>
  <el-drawer :model-value="true" title="回款核对" size="min(680px, 100vw)"
    :close-on-click-modal="!saving" :close-on-press-escape="!saving" :before-close="beforeClose"
    @update:model-value="emit('close')">
    <div class="review-toolbar">
      <el-date-picker v-model="month" type="month" value-format="YYYY-MM" format="YYYY 年 MM 月"
        aria-label="核对月份" :clearable="false" :disabled="saving" />
      <el-button :loading="loading" :disabled="saving" @click="load">刷新核对结果</el-button>
      <el-button v-if="result?.source_url" tag="a" :href="result.source_url" target="_blank" rel="noopener noreferrer">
        打开企微原表
      </el-button>
    </div>

    <el-alert v-if="loadError" :title="loadError" type="error" :closable="false" show-icon />
    <div v-loading="loading" class="review-body">
      <template v-if="result">
        <div class="review-count jc-small jc-muted">{{ result.pending }} 项待核对 · {{ result.handled }} 项已处理</div>
        <p v-if="result.pending && !result.can_manage" class="jc-small jc-muted">有全公司经营数据和更正开票与到账权限的账号可以提交核对结果。</p>
        <el-empty v-if="!result.items.length" description="所选月份没有待处理的核对项" :image-size="76" />
        <article v-for="item in result.items" :key="item.key" class="review-item">
          <div class="review-heading">
            <strong>{{ item.name || item.reason }}</strong>
            <el-tag v-if="item.automatic" type="success" effect="plain" size="small">已自动处理</el-tag>
            <el-tag v-else-if="item.decision" type="success" effect="plain" size="small">已处理</el-tag>
          </div>
          <div class="jc-small jc-muted">{{ [item.customer, item.sheet_name, item.cells.join('、')].filter(Boolean).join(' · ') }}</div>
          <p v-if="item.name" class="jc-small jc-muted">{{ item.reason }}</p>
          <blockquote v-if="item.text">{{ item.text }}</blockquote>
          <dl v-if="item.control" class="review-values jc-num">
            <div><dt>原表合计</dt><dd>{{ money(item.control.source) }} 元</dd></div>
            <div><dt>逐笔合计</dt><dd>{{ money(item.control.calculated) }} 元</dd></div>
            <div><dt>明细与原表差额</dt><dd>{{ money(item.control.difference) }} 元</dd></div>
          </dl>
          <div v-if="item.verified?.length" class="jc-small jc-muted">
            已计入的明细
            <ul>
              <li v-for="(payment, index) in item.verified" :key="index">
                {{ payment.date || '日期未注明' }} · {{ money(payment.amount) }} 元
              </li>
            </ul>
          </div>
          <div v-if="item.automatic" class="decision-note">
            <strong>已采用逐笔合计</strong>
            <p>{{ item.automatic.count }} 笔回款均有到账依据。{{ evidenceText(item.automatic) }}</p>
          </div>
          <div v-else-if="item.decision" class="decision-note">
            <strong>{{ actionNames[item.decision.action] }}</strong>
            <div v-for="(payment, index) in item.decision.payments" :key="index">
              {{ payment.date }} · {{ money(payment.amount) }} 元
            </div>
            <p>{{ item.decision.reason }}</p>
            <span class="jc-small jc-muted">{{ [item.decision.author, datetime(item.decision.at)].filter(Boolean).join(' · ') }}</span>
          </div>

          <el-form v-if="editing?.key === item.key" label-position="top" class="review-form" @submit.prevent="save(item)">
            <div v-if="editing.action === 'confirm'">
              <div v-for="(payment, index) in editing.payments" :key="index" class="payment-fields">
                <el-form-item :label="`到账日期 ${index + 1}`" required>
                  <el-date-picker v-model="payment.date" type="date" value-format="YYYY-MM-DD" :editable="false"
                    :disabled-date="outsideMonth" :clearable="false" :disabled="saving" />
                </el-form-item>
                <el-form-item :label="`到账金额（元）${index + 1}`" required>
                  <el-input v-model.trim="payment.amount" inputmode="decimal" :disabled="saving" />
                </el-form-item>
                <el-button v-if="editing.payments.length > 1" link type="danger" :disabled="saving"
                  @click="editing.payments.splice(index, 1)">移除</el-button>
              </div>
              <el-button link type="primary" :disabled="saving || editing.payments.length >= 20"
                @click="editing.payments.push({ date: '', amount: '' })">再加一笔</el-button>
            </div>
            <el-form-item label="核对依据" required>
              <el-input v-model.trim="editing.reason" type="textarea" :rows="2" maxlength="500"
                placeholder="例如银行流水日期及凭证编号" :disabled="saving" />
            </el-form-item>
            <el-alert v-if="saveError" :title="saveError" type="error" show-icon :closable="false" />
            <div class="review-actions">
              <el-button :disabled="saving" @click="editing = null">取消</el-button>
              <el-button native-type="submit" type="primary" :loading="saving" :disabled="!canSubmit">
                {{ actionNames[editing.action] }}
              </el-button>
            </div>
          </el-form>
          <div v-else-if="result.can_manage" class="review-actions">
            <el-button v-if="item.decision || item.automatic" link type="primary" :disabled="saving" @click="edit(item, 'reopen')">
              重新打开
            </el-button>
            <el-button v-for="action in item.decision ? [] : item.actions" :key="action" :disabled="saving"
              :type="action === 'exclude' ? 'default' : 'primary'" @click="edit(item, action)">
              {{ actionNames[action] }}
            </el-button>
            <p v-if="!item.decision && !item.automatic && !item.actions.length" class="jc-small jc-muted">
              {{ item.kind === 'layout' ? '请在企微原表修正列后同步。' : '请先处理明细疑点，或在企微原表修正合计。' }}
            </p>
          </div>
        </article>
      </template>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { datetime } from '@/utils/format'

const props = defineProps({ period: { type: String, required: true } })
const emit = defineEmits(['close', 'saved'])
const month = ref(props.period)
const result = ref(null), loading = ref(false), saving = ref(false)
const loadError = ref(''), saveError = ref(''), editing = ref(null)
const path = '/business-workbook/collections/receipt-review'
const actionNames = { confirm: '补计实际回款', exclude: '标记为非实际回款', detail: '确认采用逐笔合计', reopen: '重新打开核对' }
const money = value => Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 6 })
const isoDay = day => `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, '0')}-${String(day.getDate()).padStart(2, '0')}`
const outsideMonth = day => isoDay(day).slice(0, 7) !== month.value || isoDay(day) > isoDay(new Date())
const canSubmit = computed(() => editing.value?.reason && editing.value.payments.every(payment =>
  payment.date && /^(?:0|[1-9]\d{0,11})(?:\.\d{1,2})?$/.test(payment.amount) && Number(payment.amount) > 0))
let request = 0

function evidenceText({ count, bank_count }) {
  const sources = []
  if (bank_count) sources.push(`${bank_count} 笔匹配银行明细`)
  if (count > bank_count) sources.push(`${count - bank_count} 笔通过合同收款记录核实`)
  return sources.join('，') + '。'
}

async function load() {
  const id = ++request
  loading.value = true
  loadError.value = ''
  editing.value = null
  try {
    const data = await api.get(path, { period: month.value }, { silent: true })
    if (id === request) result.value = data
  } catch (error) {
    if (id === request) {
      result.value = null
      loadError.value = error.message
    }
  } finally {
    if (id === request) loading.value = false
  }
}

function edit(item, action) {
  const suggestions = item.suggested?.length ? item.suggested : [{ date: '', amount: '' }]
  editing.value = {
    key: item.key, action, reason: '',
    payments: action === 'confirm' ? suggestions.map(payment => ({ date: payment.date || '', amount: payment.amount })) : [],
  }
  saveError.value = ''
}

async function save(item) {
  if (saving.value || !canSubmit.value) return
  const draft = editing.value
  saving.value = true
  saveError.value = ''
  try {
    result.value = await api.post(`${path}/${item.key}?period=${month.value}`, {
      revision: result.value.revision, expected_review_id: item.version, action: draft.action, reason: draft.reason,
      payments: draft.payments,
    }, { silent: true })
    editing.value = null
    ElMessage.success('核对结果已保存')
    emit('saved')
  } catch (error) {
    saveError.value = error.message
  } finally {
    saving.value = false
  }
}

function beforeClose(done) {
  if (!saving.value) done()
}
watch(month, load, { immediate: true })
onBeforeUnmount(() => { request++ })
</script>

<style scoped>
.review-toolbar, .review-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.review-toolbar :deep(.el-button), .review-actions :deep(.el-button) { margin-left: 0; }
.review-toolbar :deep(.el-date-editor) { width: 145px; }
.review-body { min-height: 130px; }
.review-count { margin: 16px 0 12px; }
.review-item { border: 1px solid var(--jc-border); border-radius: 9px; padding: 14px; margin-bottom: 12px; }
.review-heading { display: flex; justify-content: space-between; gap: 8px; align-items: start; margin-bottom: 4px; }
.review-item blockquote { margin: 10px 0; padding: 10px; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--jc-bg); border-radius: 6px; }
.review-values { display: flex; flex-wrap: wrap; gap: 10px 20px; }
.review-values dt { font-size: 12px; color: var(--jc-ink-3); }
.review-values dd { margin: 2px 0 0; font-weight: 600; }
.review-item ul { margin: 4px 0 8px; padding-left: 20px; }
.review-actions { justify-content: flex-end; margin-top: 12px; }
.decision-note { padding-top: 10px; overflow-wrap: anywhere; }
.decision-note p { margin: 4px 0; }
.review-form { margin-top: 10px; }
.payment-fields { display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }
.payment-fields :deep(.el-date-editor) { width: 155px; }
.payment-fields :deep(.el-input) { max-width: 155px; }
@media (max-width: 520px) {
  .review-item { padding: 10px; }
  .payment-fields :deep(.el-form-item) { flex: 1 1 125px; }
  .payment-fields :deep(.el-date-editor), .payment-fields :deep(.el-input) { width: 100%; max-width: none; }
}
</style>
