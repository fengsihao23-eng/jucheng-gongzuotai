<template>
  <section v-if="canReport || canManage || canReview" class="operating-bar mt-16">
    <div class="bar-title"><b>项目经营报表</b><span v-if="allStatements">全部项目 · </span><span>按月查看收款、成本、费用和利润</span></div>
    <div class="tools">
      <el-button v-if="canReport" type="primary" :icon="DataAnalysis" @click="open('card')">生成经营报表</el-button>
      <el-button v-if="canManage" @click="open('manage')">数据管理</el-button>
      <el-button v-if="canReview" :icon="Checked" @click="open('review')">财务核对</el-button>
      <el-button v-if="canReport" link type="primary" @click="open('source')">数据来源说明</el-button>
    </div>
  </section>
  <el-dialog v-model="visible" title="项目经营报表" width="min(1680px, 97vw)" top="3vh" append-to-body
             destroy-on-close :before-close="beforeClose" :close-on-click-modal="false" class="operating-dialog" @close="cancel">
    <div v-loading="catalogLoading" class="workspace">
      <div class="tools">
        <el-select v-model="selected" filterable :placeholder="allStatements ? '搜索全部项目或编号' : '搜索项目或编号'" aria-label="经营报表项目"
                   class="project-picker" popper-class="operating-project-options" :disabled="busy || dirty" @change="load">
          <el-option-group v-for="group in groups" :key="group.name" :label="group.name">
            <el-option v-for="item in group.items" :key="item.key" :value="item.key" :label="projectName(item)">
              <span>{{ projectName(item) }}</span><small v-if="item.report_only">只读</small>
            </el-option>
          </el-option-group>
        </el-select>
        <el-date-picker v-model="year" type="year" format="YYYY 年" value-format="YYYY" aria-label="经营年度"
                        :clearable="false" :disabled="busy || dirty" :disabled-date="d => d.getFullYear() < 2000 || d.getFullYear() > 2099"
                        style="width: 126px" @change="load" />
        <el-button :icon="Refresh" :disabled="busy || dirty || !selected" :loading="loading" @click="load">重新生成</el-button>
        <span class="jc-spacer" />
        <el-button v-if="tab === 'card' && report" :icon="Download" aria-label="保存卡片图片" class="save-card" @click="card?.save()"><span>保存卡片图片</span></el-button>
      </div>
      <el-tabs :model-value="tab" :before-leave="() => !busy && !dirty" @update:model-value="switchTab">
        <el-tab-pane v-if="canReport" label="经营分析表" name="card" />
        <el-tab-pane v-if="canManage" :disabled="readOnly" label="数据管理" name="manage" />
        <el-tab-pane v-if="canReview" :disabled="readOnly" label="财务核对" name="review" />
        <el-tab-pane v-if="canReport" label="数据来源说明" name="source" />
      </el-tabs>
      <p v-if="readOnly" class="jc-muted jc-small readonly-note">此运营项目的经营报表仅供查看。</p>
      <div v-loading="loading" class="content">
        <el-empty v-if="error" :description="error"><el-button @click="open(tab)">重试</el-button></el-empty>
        <el-empty v-else-if="!selected && !catalogLoading" description="暂无可查看的项目，请核对项目团队和可见范围" />
        <template v-else-if="report">
          <template v-if="tab === 'card'">
            <StatementCard ref="card" :report="report" :metrics="catalog.metrics" />
            <div class="under">
              <span v-if="report.reconciliation?.some(m => m.revision)">已含财务核对差额 · {{ report.reconciliation.filter(m => m.revision).length }} 个月已核对</span>
              <span v-if="report.reconciliation?.some(m => m.stale)" class="jc-warn">来源有变化，待财务复核。</span>
              <span>单位为元 · {{ datetime(report.generated_at) }} 生成</span>
              <span v-if="report.equipment_fallback?.count">设备成本中有 {{ report.equipment_fallback.count }} 条企微审批补充，共 {{ yuanAmount(report.equipment_fallback.amount) }} 元</span>
              <span v-if="report.equipment_fallback?.skipped" class="jc-warn">{{ report.equipment_fallback.skipped }} 条设备审批未重复计入{{ !readOnly && canManage ? '，可在数据管理核对' : '' }}</span>
              <span v-if="!report.has_data" class="jc-warn">本年暂无已归集金额</span>
              <span v-if="incomplete" class="jc-warn">工资社保或税费尚未填齐，利润暂按已登记金额计算</span>
              <span v-if="report.review.invalid" class="jc-warn">{{ report.review.invalid }} 条费用明细待核对</span>
              <span v-if="report.review.pending">{{ report.review.pending }} 条费用明细审批中</span>
              <span v-if="report.review.excluded">{{ report.review.excluded }} 条已移除</span>
            </div>
          </template>
          <FinanceReview v-model:month="reviewMonth" @dirty="dirty = $event" v-else-if="tab === 'review'" :report="report" :catalog="catalog" :params="params"
                         @busy="busy = $event" @saved="saved" />
          <StatementEntries v-else-if="tab === 'manage'" :report="report" :params="params" :catalog="catalog"
                            @busy="busy = $event" @saved="saved" />
          <div v-else class="sources">
            <h3>本次取数</h3>
            <p>{{ report.project.name }} · {{ year }} 年 · {{ datetime(report.generated_at) }} 生成</p>
            <div class="source-counts">
              <span v-for="(value, key) in report.counts" :key="key">{{ key }} <b>{{ value }} 条</b></span>
              <span v-if="!Object.keys(report.counts).length">暂无计入本年的明细</span>
            </div>
            <p>审批中 {{ report.review.pending }} 条，缺少费用类型、有效金额、日期或施工付款方式等待核对 {{ report.review.invalid }} 条，已移除 {{ report.review.excluded }} 条。以上均未计入。</p>
            <h3>工作台与财务核对</h3>
            <dl>
              <dt>合同金额</dt><dd>按合同签订日汇总关联的有效合同，剔除已删除、已终止记录。合并核算项目仅在有完整权限时合并。</dd>
              <dt>已开票金额</dt><dd>按开票日统计已确认的发票净额，扣除红冲，剔除作废发票。{{ report.ledger ? '同时读取开票台账，按发票号、审批号或无票号时的同日同额笔数防重。' : '当前账号无独立开票回款台账读取权限。' }}</dd>
              <dt>已收金额</dt><dd>{{ report.daily ? '按运营项目的日收入汇总，沿用已核对的排除记录和渠道设置，同一笔不再叠加合同回款。' : '按到账日汇总合同回款。' + (report.ledger ? '收款记录明细按项目唯一名称匹配，同日同额按笔数去重。' : '') }}</dd>
              <dt>未收金额</dt><dd>月末余额 = 上月余额 + 本月已开票 − 本月已收。年初余额 {{ yuanAmount(report.opening) }} 元，合计取年末余额。先收后票可能为负。</dd>
              <dt>项目成本</dt><dd>工作台按成本日期计入。采购计入设备，分包及其他成本计入其他，人工计入项目费用。历史报销按凭证科目区分。待支付快照不计入当月。</dd>
              <dt>周利润表</dt><dd>经确认纳入周利润表的企微明细按实际发生日期补计，原账优先。可在项目利润详情的「归集报销」和「采购成本」核对审批单号。</dd>
              <dt>工资社保与税费</dt><dd>财务按项目和月份上传或补录，空白保留原值，填 0 表示确认金额为零。表中“—”表示未填，合计只汇总已填金额。</dd>
            </dl>
            <h3>企业微信审批</h3>
            <p>从 2026 年 12 月 9 日零时起，按北京时间筛选提交时间，持续接收回调并每两小时对账。只统计已通过且能唯一匹配项目的明细。已归集的同一审批单只算一次，以工作台归集项目为准。没有填写项目的单据由财务在数据管理里核对归属，行政和公共支出不分摊。</p>
            <p>付款取付款日期，个人报销逐项取发生时间和费用金额。未填日期时依次使用工作台费用日、审批通过日和提交日。</p>
            <dl>
              <dt>设备成本兜底</dt><dd>同一项目同一月份，优先使用项目采购成本、报销归集和手工录入。缺少这些记录时，再取已通过的采购付款申请、费用支付申请。财务已调整的设备金额不会再叠加新审批。两类审批若单号关联且同额，或同日同额付给同一收款人，优先采用采购付款申请。被跳过的记录可在数据管理查看。</dd>
              <dt>采购付款申请</dt><dd>设备、平台采购、项目设备相关零配件及原有采购类别“其他”可补充设备成本。</dd>
              <dt>费用支付申请</dt><dd>设备采购、设备费等明确设备类目可补充设备成本。施工费对公付款计入其他成本，现金支付计入项目费用。快递费单列。人工费、安装费、项目费用（配件、耗材零星采购、杂费）和其他计入项目费用。没有填项目和类别的付款单，须由财务核实原单后归集。</dd>
              <dt>个人报销</dt><dd>交通费（含加油、充电）、外出餐费、招待费和快递费分别计入对应列。项目支出、人工费、安装费、项目专线或话费和其他计入项目费用。快递费包含运输、搬运、邮寄和跑腿费。</dd>
              <dt>招待费</dt><dd>含茶叶/酒/其他和奖金池，两列只展示其中金额。审批单独选择的“其他”仍按其模板归类。</dd>
            </dl>
            <h3>利润与更正</h3>
            <p>利润 = 当月已收 − 设备 − 其他成本 − 工资社保 − 交通费 − 外出餐费 − 快递费 − 招待费 − 项目费用 − 税费 ＋ 利润调整。未收金额及招待费的其中项不再扣减。</p>
            <p>财务核对按月保存与来源的差额，其他招待费、茶酒和奖金分别计入一次。利润可单独调整并保留原因。数据管理可补录、删除或恢复已移除的来源明细。操作只影响本项目经营表，原始审批、台账和周利润表保持不变。来源金额、日期或科目变化后要重新核对。</p>
          </div>
        </template>
      </div>
    </div>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { DataAnalysis, Download, Refresh, Checked } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import { datetime, yuanAmount } from '@/utils/format'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import StatementCard from './StatementCard.vue'
import StatementEntries from './StatementEntries.vue'
import FinanceReview from './FinanceReview.vue'
import { ElMessageBox } from 'element-plus'

const auth = useAuth()
const canReport = computed(() => auth.hasSection('profit', 'operating'))
const canManage = computed(() => auth.hasSection('profit', 'management'))
const allStatements = computed(() => auth.profile?.buttons?.includes('profit:all_statements'))
const canReview = computed(() => auth.canReviewStatements)
const url = '/reports/profit/operating'
const visible = ref(false), busy = ref(false), loading = ref(false), catalogLoading = ref(false)
const dirty = ref(false), reviewMonth = ref(new Date().getMonth() + 1)
const selected = ref(''), year = ref(''), tab = ref('card'), error = ref('')
const report = ref(null), card = ref(null), catalog = ref(null)
const params = computed(() => ({ project: selected.value, year: year.value }))
const editing = computed(() => ['manage', 'review'].includes(tab.value))
const readOnly = computed(() => !!catalog.value?.projects.find(item => item.key === selected.value)?.report_only)
const groups = computed(() => ['运营项目', '企微项目', '项目台账', '独立合同', '已归档项目'].map(name => ({
  name, items: catalog.value?.projects.filter(item => item.group === name && !(item.report_only && editing.value)) || [],
})).filter(group => group.items.length))
const projectName = item => {
  const id = item.codes[0] || (item.group === '独立合同' ? item.number : '')
  return item.name + (id ? ' · ' + (item.codes.length > 1 ? item.codes.join(' / ') : id) : '') + (item.codes.length > 1 ? '（合并核算）' : '')
}
const incomplete = computed(() => {
  const current = new Date(report.value.generated_at)
  const limit = Math.max(0, Math.min(12, (current.getFullYear() - Number(year.value)) * 12 + current.getMonth() + 1))
  return report.value.rows.slice(0, limit).some(row => row.payroll === null || row.tax === null)
})
let version = 0
async function beforeClose(done) {
  if (busy.value) return
  if (dirty.value) {
    try { await ElMessageBox.confirm('本次核对尚未保存，确定放弃修改并关闭？', '放弃本次修改', { type: 'warning' }) }
    catch { return }
  }
  done()
}
function cancel() {
  dirty.value = false
  version++
  report.value = null
  busy.value = false
  catalogLoading.value = loading.value = false
}
async function open(mode, code) {
  tab.value = mode
  visible.value = true
  report.value = null
  error.value = ''
  catalogLoading.value = true
  const ticket = ++version
  try {
    const data = await api.get(url + '/projects')
    if (ticket !== version) return
    catalog.value = data
    year.value ||= String(data.year)
    const preferred = data.projects.find(item => !(editing.value && item.report_only) &&
      (code ? item.codes.includes(code) : item.key === selected.value))
    selected.value = preferred?.key || (code ? '' : groups.value[0]?.items[0]?.key || '')
    if (code && !preferred) error.value = '项目范围已变化，请重新选择项目'
    catalogLoading.value = false
    if (selected.value) await load()
  } catch (e) {
    if (ticket === version) { catalogLoading.value = false; error.value = e.message }
  }
}
async function load() {
  if (!selected.value || !visible.value) return
  const ticket = ++version
  loading.value = true
  error.value = ''
  report.value = null
  try {
    const result = await api.get(url, { ...params.value, details: tab.value === 'manage',
      view: tab.value === 'review' ? 'review' : 'operating' })
    if (ticket === version) report.value = result
  } catch (e) {
    if (ticket === version) error.value = e.message
  } finally {
    if (ticket === version) loading.value = false
  }
}
function switchTab(next) {
  if (readOnly.value && ['manage', 'review'].includes(next)) return
  if (!busy.value && !dirty.value && next !== tab.value) {
    tab.value = next
    if (next === 'manage' || next === 'review' || !report.value) load()
  }
}
function saved() {
  dirty.value = false
  load()
}
useBusinessRefresh(load, { interval: AUTO_REFRESH_MS, enabled: () => visible.value && !busy.value && tab.value === 'card' })
defineExpose({ open })
</script>

<style scoped>
.operating-bar, .bar-title, .tools, .under, .source-counts { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.operating-bar { justify-content: space-between; padding: 13px 18px; background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: var(--jc-radius); }
.bar-title { color: var(--jc-ink-3); font-size: 13px; }
.bar-title b { font-size: 15px; color: var(--jc-ink); }
.tools :deep(.el-button + .el-button) { margin-left: 0; }
.project-picker { width: min(430px, 100%); }
:global(.operating-project-options.el-popper) { max-width: min(560px, 96vw); }
:global(.operating-project-options .el-select-dropdown__item) { height: auto; white-space: normal; line-height: 1.5; padding-block: 8px; overflow-wrap: anywhere; }
:global(.operating-project-options small) { margin-left: 8px; color: var(--jc-ink-3); }
.workspace { min-height: 230px; max-height: calc(94dvh - 80px); display: flex; flex-direction: column; }
.workspace > :not(.content) { flex-shrink: 0; }
.readonly-note { margin: 0 0 6px; }
.workspace :deep(.el-tabs__header) { margin: 8px 0; }
.content { min-height: 150px; max-height: calc(92vh - 155px); overflow: auto; }
.under { margin: 12px 2px 3px; font-size: 12px; color: var(--jc-ink-3); gap: 6px 20px; }
.sources { max-width: 970px; margin: 16px auto 26px; color: var(--jc-ink-2); line-height: 1.8; }
.sources h3 { font-size: 16px; margin: 20px 0 8px; color: var(--jc-ink); }
.sources p { margin: 6px 0; }
.sources dl { display: grid; grid-template-columns: 130px 1fr; margin: 0; }
.sources dt, .sources dd { margin: 0; padding: 9px 0; border-bottom: 1px solid var(--jc-line-2); }
.sources dt { font-weight: 600; }
.source-counts span { border: 1px solid var(--jc-line); padding: 3px 11px; border-radius: 5px; font-size: 13px; }
@media (max-width: 680px) {
  .project-picker { width: 100%; }
  :global(.operating-project-options.el-popper) { max-width: calc(100vw - 56px); }
  .workspace > .tools { gap: 6px; }
  .save-card { width: 32px; padding: 0; }
  .save-card :deep(span) { display: none; }
  .content { max-height: 62vh; }
  .sources dl { grid-template-columns: 98px 1fr; }
  .sources dt { font-size: 13px; }
  .tools { gap: 7px; }
}
</style>
