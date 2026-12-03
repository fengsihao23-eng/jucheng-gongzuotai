<template>
  <div class="jc-page">
    <PageHeader eyebrow="技术服务部" title="技术部工单">
      <template #meta>
        <p class="source">
          <span>{{ report?.source_mode === 'mock' ? '企业微信项目工单 · 联调数据' : '企业微信 · 项目工单审批' }}</span>
          <span v-if="report?.lead_name">牵头人 {{ report.lead_name }}</span>
          <span v-if="report?.last_synced_at">最近同步 {{ timestamp(report.last_synced_at) }}</span>
          <span v-if="report">每 2 小时自动刷新</span>
        </p>
      </template>
      <el-select v-if="canViewTeam" v-model="scope" aria-label="统计范围" style="width: 152px" @change="reloadScope">
        <el-option label="售后工程师工单" value="after_sales" />
        <el-option label="技术服务部工单" value="department" />
        <el-option v-if="canViewAll" label="全部项目工单" value="all" />
      </el-select>
      <el-date-picker v-model="month" type="month" format="YYYY 年 MM 月" value-format="YYYY-MM"
                      aria-label="统计月份" :clearable="false" style="width: 164px" @change="reloadScope" />
      <el-button :icon="Refresh" :loading="loading" @click="load()">刷新统计</el-button>
    </PageHeader>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" class="mt-16" />
    <section class="metrics" v-loading="loading">
      <Kpi label="本月提交工单" :value="report?.totals.order_count" unit="张" hint="以审批提交时间归月" />
      <Kpi label="其中已接单" :value="report?.totals.accepted_count" unit="张" hint="本月提交的工单" />
      <Kpi label="其中已完成" :value="report?.totals.submitted_completed_count" unit="张" hint="本月提交的工单" />
      <Kpi label="本月按时接单率" :value="rate(report?.totals.response_rate)" hint="以本月派单量为分母" />
    </section>

    <el-alert v-if="report?.unverified_count" type="warning" show-icon :closable="false" class="mt-16"
              :title="`${report.unverified_count} 张本月工单的审批节点时间待核对，详见工单明细。`" />

    <Panel v-if="report?.after_sales" class="mt-16" title="售后人员月度汇总"
           :sub="`${report.after_sales.headcount} 位在职售后工程师 · 本月工单 ${report.after_sales.order_count} 张`"
           :padding="false" :loading="loading">
      <el-table :data="afterSalesPeople" :row-key="row => row.owner_id" empty-text="通讯录暂无在职售后工程师">
        <el-table-column label="售后人员" min-width="104" fixed>
          <template #default="{ row }">
            <button v-if="report.owners.some(owner => owner.id === row.owner_id)"
                    class="text-button" @click="showOwner(row.owner_id)">{{ row.owner_name }}</button>
            <span v-else>{{ row.owner_name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="order_count" label="月工单数量" min-width="96" align="right" />
        <el-table-column prop="timely_response_count" label="月按时接单数量" min-width="113" align="right" />
        <el-table-column prop="timely_completion_count" label="月按时完成工单数量" min-width="128" align="right" />
        <el-table-column label="月按时接单率" min-width="105" align="right">
          <template #default="{ row }">{{ rate(row.response_rate) }}</template>
        </el-table-column>
        <el-table-column label="月按时完成率" min-width="105" align="right">
          <template #default="{ row }">
            <el-tooltip :disabled="!row.due_count" :content="`${row.timely_completion_count} 张按时完成 ÷ ${row.due_count} 张应关闭`">
              <span>{{ rate(row.completion_rate) }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column prop="completed_count" label="当月实际完成" min-width="105" align="right" />
        <el-table-column label="售后部门月工单总数" min-width="133" align="right">
          <template #default>{{ report.after_sales.order_count }}</template>
        </el-table-column>
        <el-table-column label="人均工单" min-width="86" align="right">
          <template #default>{{ decimal(report.after_sales.average) }}</template>
        </el-table-column>
        <el-table-column label="达部门人均工单率" min-width="130" align="right">
          <template #default="{ row }">{{ rate(row.average_rate) }}</template>
        </el-table-column>
        <el-table-column label="绩效得分" min-width="100" align="right" fixed="right">
          <template #default="{ row }">
            <el-popover v-if="row.performance" title="绩效得分明细" trigger="click" placement="left" :width="284">
              <template #reference>
                <button type="button" class="text-button score-value jc-num"
                        :aria-label="`${row.owner_name}绩效得分 ${row.performance.total} 分，查看计算明细`">
                  {{ row.performance.total }}
                </button>
              </template>
              <dl class="score-breakdown">
                <div v-for="item in row.performance.breakdown" :key="item.key">
                  <dt>{{ item.label }} <small>{{ item.rate }} × {{ item.weight }} 分</small></dt>
                  <dd>{{ item.points }} 分</dd>
                </div>
                <div class="score-total"><dt>合计</dt><dd>{{ row.performance.total }} 分</dd></div>
              </dl>
              <p class="score-rule jc-muted jc-small">处理量按最高 150% 计。单项得分截取两位小数后相加。</p>
            </el-popover>
            <span v-else title="有指标缺少统计数据，暂无法计算">—</span>
          </template>
        </el-table-column>
      </el-table>
    </Panel>

    <Panel v-if="report" class="mt-16" title="人员工单类型统计" sub="按工单负责人统计，点击数量查看明细"
           :padding="false" :loading="loading">
      <el-table :data="report.type_breakdown || []" :row-key="row => JSON.stringify([row.owner_id, row.order_type])"
                empty-text="该月暂无工单" max-height="420">
        <el-table-column prop="owner_name" label="工单负责人" min-width="112" />
        <el-table-column prop="order_type" label="工单类型" min-width="124" show-overflow-tooltip />
        <el-table-column label="本月提交" min-width="100" align="right">
          <template #default="{ row }">
            <button v-if="row.order_count" type="button" class="text-button jc-num"
              :aria-label="`${row.owner_name} ${row.order_type} 本月提交 ${row.order_count} 张`"
              @click="showType(row, 'submitted')">{{ row.order_count }}</button>
            <span v-else>0</span>
          </template>
        </el-table-column>
        <el-table-column prop="accepted_count" label="其中已接单" min-width="100" align="right" />
        <el-table-column label="当月完成" min-width="100" align="right">
          <template #default="{ row }">
            <button v-if="row.completed_count" type="button" class="text-button jc-num"
              :aria-label="`${row.owner_name} ${row.order_type} 当月完成 ${row.completed_count} 张`"
              @click="showType(row, 'completed')">{{ row.completed_count }}</button>
            <span v-else>0</span>
          </template>
        </el-table-column>
        <el-table-column prop="carryover_completed_count" label="其中跨月完成" min-width="110" align="right" />
      </el-table>
    </Panel>

    <Panel ref="details" class="mt-16" title="工单明细" :sub="detailSummary"
           :padding="false" :loading="loading">
      <template #extra>
        <el-popover placement="bottom-end" :width="310" trigger="click">
          <template #reference><el-button link type="primary">统计口径</el-button></template>
          <ul class="rules">
            <li>工单按审批编号去重，归到表单负责人。接单与完成时间取企业微信的办理与完成节点。</li>
            <li>从提交到办理或负责人转交，累计 3 小时内为按时响应。每日 18:00 至次日 08:30 暂停响应计时。</li>
            <li>从接单到完成节点同意，24 小时内为按时完成。完成率的分母为本月派单中已完成或已到完成时限的工单。</li>
            <li>售后部门月工单总数为在职售后工程师的「月工单数量」之和。人均工单为该总数除以在职售后工程师人数，包含零单人员。</li>
            <li>当月实际完成按节点完成时间归月，包含以前月份提交的工单。达部门人均工单率为个人当月实际完成量除以人均工单。</li>
            <li>工单类型优先取企微表单。历史工单按主题中明确且唯一的类别关键词归类，其余列为「未分类」。</li>
          </ul>
        </el-popover>
      </template>
      <div class="filters">
        <el-radio-group v-model="basis" aria-label="明细归月方式" @change="changeBasis">
          <el-radio-button value="submitted">按提交月</el-radio-button>
          <el-radio-button value="completed">按完成月</el-radio-button>
        </el-radio-group>
        <el-input v-model.trim="keyword" clearable class="search" aria-label="搜索工单"
                  placeholder="审批编号、主题、项目或类型" maxlength="100" @change="search" />
        <el-select v-if="report?.after_sales" v-model="owner" clearable filterable class="filter-control"
                   :empty-values="[null, undefined]" :value-on-clear="null"
                   aria-label="工单负责人" placeholder="全部负责人" @change="reloadDetails">
          <el-option v-for="person in report.owners" :key="person.id" :label="person.name" :value="person.id" />
        </el-select>
        <el-select v-model="orderType" clearable filterable class="filter-control" :value-on-clear="''"
                   aria-label="工单类型" placeholder="全部工单类型" @change="reloadDetails">
          <el-option v-for="type in report?.order_types || []" :key="type" :label="type" :value="type" />
        </el-select>
        <el-select v-if="basis === 'submitted'" v-model="stage" clearable class="filter-control" aria-label="工单状态"
                   placeholder="全部状态" @change="reloadDetails">
          <el-option v-for="(status, key) in stages" :key="key" :value="key" :label="status.label" />
        </el-select>
      </div>
      <el-table :data="detailReport?.items || []" row-key="sp_no" empty-text="该条件下暂无工单" @row-contextmenu="orderMenu">
        <el-table-column label="审批编号" width="140">
          <template #default="{ row }">
            <button v-record-delete="orderRemoval(row)" class="text-button jc-num" @click="selected = row">{{ row.sp_no }}</button>
          </template>
        </el-table-column>
        <el-table-column prop="subject" label="工单主题" min-width="215" show-overflow-tooltip />
        <el-table-column prop="order_type" label="工单类型" min-width="112" show-overflow-tooltip />
        <el-table-column prop="project" label="所属项目" min-width="115" show-overflow-tooltip />
        <el-table-column prop="owner_name" label="工单负责人" min-width="112" show-overflow-tooltip />
        <el-table-column v-for="column in timeColumns" :key="column.key" :label="column.label" width="126">
          <template #default="{ row }"><time class="jc-num">{{ timestamp(row[column.key]) }}</time></template>
        </el-table-column>
        <el-table-column label="工单状态" width="112">
          <template #default="{ row }">
            <el-tag :type="stages[row.stage].type" size="small">{{ stages[row.stage].label }}</el-tag>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="detailReport?.total > pageSize" class="pagination">
        <el-pagination :current-page="page" :page-size="pageSize" :total="detailReport.total"
                       :pager-count="5" layout="prev, pager, next" @update:current-page="changePage" />
      </div>
    </Panel>

    <el-dialog :model-value="!!selected" title="审批时间明细" width="min(550px, calc(100vw - 24px))"
               @close="selected = null">
      <template v-if="selected">
        <div class="detail-title">
          <strong v-record-delete="orderRemoval(selected)" :tabindex="canDeleteOrder ? 0 : undefined">{{ selected.subject }}</strong>
          <el-tag :type="stages[selected.stage].type" size="small">{{ stages[selected.stage].label }}</el-tag>
        </div>
        <dl class="approval-meta">
          <dt>审批编号</dt><dd>{{ selected.sp_no }}</dd>
          <dt>所属项目</dt><dd>{{ selected.project || '—' }}</dd>
          <dt>工单负责人</dt><dd>{{ selected.owner_name }}</dd>
          <dt>工单类型</dt><dd>{{ selected.order_type }} <small class="jc-muted">{{ typeOrigins[selected.order_type_source] }}</small></dd>
          <template v-if="selected.urgency"><dt>紧急程度</dt><dd>{{ selected.urgency }}</dd></template>
          <template v-if="selected.expected_completion"><dt>期望完成时间</dt><dd>{{ selected.expected_completion }}</dd></template>
          <template v-if="selected.remarks"><dt>备注</dt><dd class="order-remarks">{{ selected.remarks }}</dd></template>
        </dl>
        <ol class="timeline">
          <li>
            <div><b>提交工单</b><time>{{ fullTimestamp(selected.submitted_at) }}</time></div>
          </li>
          <li v-if="selected.transferred_at">
            <div><b>流程转交</b><time>{{ fullTimestamp(selected.transferred_at) }}</time></div>
          </li>
          <li>
            <div><b>接单</b><time>{{ fullTimestamp(selected.accepted_at) }}</time></div>
            <small>{{ selected.accepted_by ? selected.accepted_by + ' · ' : '' }}{{ timingLabels[selected.response] }} · 响应时限 {{ fullTimestamp(selected.response_due) }}</small>
          </li>
          <li>
            <div><b>完成工单</b><time>{{ fullTimestamp(selected.completed_at) }}</time></div>
            <small>{{ selected.completed_by ? selected.completed_by + ' · ' : '' }}{{ timingLabels[selected.completion] }}<template v-if="selected.completion_due"> · 完成时限 {{ fullTimestamp(selected.completion_due) }}</template></small>
          </li>
        </ol>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Refresh } from '@element-plus/icons-vue'
import api from '@/api/client'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { recordRemoval, rowDeletion } from '@/composables/useRecordDeletion'
import { useAuth } from '@/store/auth'
import { formatWorkOrderRate as rate, workOrderPerformance } from './technicalOrderPerformance'

const timeZone = 'Asia/Shanghai'
const monthFormatter = new Intl.DateTimeFormat('sv-SE', { timeZone, year: 'numeric', month: '2-digit' })
const compactFormatter = new Intl.DateTimeFormat('en-US', {
  timeZone, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
const fullFormatter = new Intl.DateTimeFormat('sv-SE', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
const decimalFormatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const timestamp = value => value ? compactFormatter.format(new Date(value)).replace(',', '') : '—'
const fullTimestamp = value => value ? fullFormatter.format(new Date(value)) : '—'
const decimal = value => value == null ? '—' : decimalFormatter.format(value)

const timeColumns = [
  { key: 'submitted_at', label: '提交时间' },
  { key: 'accepted_at', label: '接单时间' },
  { key: 'completed_at', label: '完成工单时间' },
]
const stages = {
  waiting: { label: '待接单', type: 'warning' },
  in_progress: { label: '处理中', type: 'primary' },
  completed: { label: '已完成', type: 'success' },
  unverified: { label: '待核对', type: 'info' },
}
const timingLabels = { on_time: '按时', late: '超时', overdue: '已超时', pending: '计时中', not_started: '等待接单', unknown: '待核对' }
const typeOrigins = { form: '企微表单', subject: '主题识别', unclassified: '待核对' }

const auth = useAuth()
const canViewAll = computed(() => auth.profile?.is_admin || auth.can('technical_orders:team'))
const canViewTeam = computed(() => canViewAll.value || auth.can('technical_orders:department'))
const canDeleteOrder = computed(() => auth.profile?.is_admin || auth.hasDeleteGrant)
const month = ref(monthFormatter.format(new Date()))
const scope = ref(canViewTeam.value && !canViewAll.value ? 'department' : 'after_sales')
const basis = ref('submitted')
const owner = ref(null)
const orderType = ref('')
const stage = ref('')
const keyword = ref('')
const page = ref(1)
const pageSize = 15
const report = ref(null)
const loading = ref(false)
const error = ref('')
const selected = ref(null)
const details = ref(null)
const afterSalesPeople = computed(() => (report.value?.after_sales?.people || []).map(row => ({
  ...row, performance: workOrderPerformance(row),
})))
const detailReport = computed(() => report.value?.basis === basis.value ? report.value : null)
const detailSummary = computed(() => {
  const count = `共 ${detailReport.value?.total ?? 0} 张`
  const totals = detailReport.value?.totals
  return basis.value === 'completed' && totals
    ? `${count} · 本范围当月实际完成 ${totals.completed_count} 张，含 ${totals.carryover_completed_count} 张跨月工单`
    : count
})
let appliedKeyword = ''
let requestNumber = 0

const orderRemoval = row => canDeleteOrder.value && recordRemoval('technical-order', row.sp_no,
  `${row.subject} · ${row.sp_no}`, async () => {
    if (selected.value?.sp_no === row.sp_no) selected.value = null
    await load()
  }, { title: '删除项目工单', description: '确认从工作台移除此工单？移除后统计会更新，企业微信原审批和工作台操作记录可供核对。' })
const orderMenu = rowDeletion(orderRemoval)

async function load(background = false) {
  const request = ++requestNumber
  if (!background) {
    loading.value = true
    error.value = ''
  }
  try {
    const data = await api.get('/technical-orders', {
      month: month.value, scope: scope.value, basis: basis.value, owner: owner.value ?? undefined,
      stage: stage.value || undefined, order_type: orderType.value || undefined,
      keyword: appliedKeyword || undefined, page: page.value, page_size: pageSize,
    }, { silent: true })
    if (request !== requestNumber) return
    report.value = data
    error.value = ''
    const last = Math.max(1, Math.ceil(data.total / pageSize))
    if (page.value > last) {
      page.value = last
      return load(background)
    }
    if (selected.value) await refreshSelected(data.items, request)
  } catch (err) {
    if (request === requestNumber && (!background || !report.value)) error.value = err.message
  } finally {
    if (request === requestNumber) loading.value = false
  }
}

async function refreshSelected(items, request) {
  const number = selected.value.sp_no
  let latest = items.find(row => row.sp_no === number)
  if (!latest) {
    // 工单状态变化后可能移出当前筛选或分页，明细仍按审批编号更新。
    const result = await api.get('/technical-orders', {
      month: month.value, scope: scope.value, basis: 'either', sp_no: number, page_size: 1,
    }, { silent: true })
    latest = result.items[0]
  }
  if (request === requestNumber && selected.value?.sp_no === number) selected.value = latest || null
}

function changePage(value) {
  if (page.value === value) return
  page.value = value
  load()
}

function reloadDetails() {
  page.value = 1
  load()
}

function search() {
  appliedKeyword = keyword.value
  reloadDetails()
}

function reloadScope() {
  owner.value = null
  orderType.value = ''
  report.value = null
  reloadDetails()
}

function changeBasis() {
  stage.value = ''
  reloadDetails()
}

function showOwner(id) {
  owner.value = id
  reloadDetails()
  details.value?.$el.scrollIntoView({ block: 'start', behavior: 'smooth' })
}

function showType(row, periodBasis) {
  basis.value = periodBasis
  orderType.value = row.order_type
  stage.value = ''
  keyword.value = appliedKeyword = ''
  showOwner(row.owner_id)
}

onMounted(load)
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => !loading.value && !document.hidden })
</script>

<style scoped>
.source { display: flex; flex-wrap: wrap; gap: 6px 14px; color: var(--jc-ink-3); }
.source span + span { padding-left: 14px; border-left: 1px solid var(--jc-line); }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.filters { padding: 12px 16px; display: flex; flex-wrap: wrap; gap: 8px; }
.search { width: 230px; }
.filter-control { width: 150px; }
.order-remarks { white-space: pre-wrap; overflow-wrap: anywhere; }
.text-button { font: inherit; background: none; border: 0; padding: 0; color: var(--jc-brand); cursor: pointer; }
.text-button:hover { text-decoration: underline; }
.score-value, .score-total { font-weight: 600; }
.score-breakdown { margin: 0; }
.score-breakdown > div { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; padding: 5px 0; }
.score-breakdown small { display: block; color: var(--jc-ink-3); }
.score-breakdown dd { margin: 0; font-variant-numeric: tabular-nums; white-space: nowrap; }
.score-total { border-top: 1px solid var(--jc-line); margin-top: 4px; }
.score-rule { margin: 6px 0 0; line-height: 1.55; }
.pagination { display: flex; justify-content: flex-end; padding: 12px 16px; }
.rules { margin: 0; padding-left: 18px; line-height: 1.65; }
.rules li + li { margin-top: 6px; }
.detail-title { display: flex; gap: 10px; align-items: center; justify-content: space-between; font-size: 17px; color: var(--jc-ink); }
.approval-meta { display: grid; grid-template-columns: max-content 1fr; gap: 7px 18px; margin: 16px 0; }
.approval-meta dt, .timeline small { color: var(--jc-ink-3); }
.approval-meta dd { margin: 0; }
.timeline { margin: 0; padding: 14px 0 0 23px; list-style: none; border-top: 1px solid var(--jc-line); }
.timeline li { position: relative; padding: 0 0 18px 15px; border-left: 1px solid var(--jc-line); }
.timeline li:last-child { border-left-color: transparent; padding-bottom: 0; }
.timeline li::before { content: ''; position: absolute; left: -5px; top: 5px; width: 9px; height: 9px; border-radius: 50%; background: var(--jc-brand); }
.timeline li div { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 3px 10px; }
.timeline small { display: block; margin-top: 4px; }
@media (max-width: 800px) {
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 520px) {
  .search { width: 100%; }
  .filter-control { flex: 1; min-width: 110px; }
  .source span + span { padding-left: 0; border-left: 0; }
}
</style>
