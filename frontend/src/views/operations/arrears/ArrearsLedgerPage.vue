<template>
  <div>
    <div class="jc-ar-head">
      <div>
        <div class="jc-ar-crumb">运营项目 › 项目总览 › 一键报警 › 欠款维护 › {{ title }}</div>
        <h1 class="jc-ar-title">{{ title }}</h1>
        <p class="jc-ar-subtitle">{{ subtitle }}</p>
      </div>
    </div>

    <ArrearsActions :page="page" :op="op" />

    <div class="jc-ar-info-bar">
      <div class="jc-ar-info-left"><span class="jc-ar-info-dot"></span>欠费明细台账 · <b>只读快照</b></div>
      <div>数据来自微盘目录最新一期 Excel 的「全量」sheet · 当前期次 {{ activePeriod || '—' }} · 最近刷新 {{ syncedAt }}</div>
    </div>

    <div class="jc-ar-stat">
      <div>记录数 <b>{{ section.total }} 条</b></div>
      <div>应补缴金额合计 <b>{{ amountText(section.amountTotal) }} 元</b></div>
      <div class="jc-ar-caliber">口径说明：按「全量」sheet 的「应补缴金额」列统计；统计随已提交的查询条件联动，金额与 A 页对应卡片一致。</div>
    </div>

    <div class="jc-ar-toolbar">
      <!-- 运营商与「分组」列同源（均取自 A 列「电信总体 / 移动总体」），属重复筛选，
           按需求移除运营商下拉，只保留「分组」作为该维度的筛选条件。 -->
      <el-input v-model="section.draft.keyword" :placeholder="placeholder" clearable
                style="width: 300px" aria-label="关键词" @keyup.enter="submit" />
      <label class="jc-ar-field">区域
        <el-select v-model="section.draft.region" style="width: 110px" aria-label="区域">
          <el-option v-for="item in regionOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
      </label>
      <label class="jc-ar-field">分组
        <el-select v-model="section.draft.group" style="width: 110px" aria-label="分组">
          <el-option v-for="item in groupOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
      </label>
      <el-button type="primary" size="small" @click="submit">查询</el-button>
      <el-button size="small" @click="reset">重置</el-button>
    </div>

    <div class="jc-ar-grid-wrap" v-loading="section.loading">
      <table class="jc-arrears-grid">
        <thead>
          <tr>
            <th v-for="(column, index) in columns" :key="column.key"
                :aria-sort="column.numeric ? ariaSort(dirOf(column.key)) : undefined"
                :class="[column.numeric ? sortClass(dirOf(column.key)) : '', index < 4 ? 'jc-ar-freeze jc-ar-freeze-' + (index + 1) : '']">
              <button v-if="column.numeric" type="button" class="jc-ar-sort-btn"
                      :aria-label="`${column.label}，${sortBadge(dirOf(column.key))}`"
                      @click="toggleSort(column)">
                {{ column.label }} <span class="jc-ar-sort-badge">{{ sortBadge(dirOf(column.key)) }}</span>
              </button>
              <span v-else>{{ column.label }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in section.items" :key="row.id">
            <td v-for="(column, index) in columns" :key="column.key"
                :class="[column.numeric ? 'jc-ar-num' : '', index < 4 ? 'jc-ar-freeze jc-ar-freeze-' + (index + 1) : '']"
                :title="index < 4 ? displayCell(row.values?.[column.key]) : undefined">{{ displayCell(row.values?.[column.key]) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="!section.items.length && !section.loading" class="jc-ar-empty">
        <el-empty description="暂无符合条件的记录" :image-size="80" />
      </div>
    </div>

    <div class="jc-ar-pager">
      <span>第 {{ section.page }} / {{ totalPages }} 页 · 共 {{ section.total }} 条</span>
      <el-button size="small" :disabled="section.page <= 1" @click="changePage(-1)">上一页</el-button>
      <el-button size="small" :disabled="section.page >= totalPages" @click="changePage(1)">下一页</el-button>
    </div>
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { datetime } from '@/utils/format'
import { amountText, ariaSort, sortBadge, sortClass, nextSortDir, commitDraft, resetDraftPair } from './useArrears'
import ArrearsActions from './ArrearsActions.vue'

const props = defineProps({
  op: { type: String, default: 'all' },
  page: { type: String, default: 'B' },
})
const ctx = inject('arrearsWorkspace')
const section = ctx.state.ledger
const globalState = ctx.state
const title = computed(() => (props.op === 'telecom' ? '电信欠费明细' : props.op === 'mobile' ? '移动欠费明细' : '总欠费明细'))
const subtitle = computed(() => (
  props.op === 'telecom' ? '仅显示电信欠费记录，按「全量」sheet 列只读展示'
    : props.op === 'mobile' ? '仅显示移动欠费记录，按「全量」sheet 列只读展示'
      : '全部运营商欠费记录，按「全量」sheet 列只读展示'
))
const placeholder = computed(() => (
  props.op === 'all' ? '查找学校 / 区域 / 分组 / 任意列内容' : '按学校、区域、分组等模糊查询'
))
const syncedAt = computed(() => globalState.source.syncedAt ? datetime(globalState.source.syncedAt) : '—')
const activePeriod = computed(() => globalState.source.activePeriod || globalState.overview.data?.period || '')
const columns = computed(() => section.columns.length ? section.columns : fallbackColumns)

const fallbackColumns = [
  { key: 'school_name', label: '学校名称', numeric: false },
  { key: 'area', label: '区域', numeric: false },
  { key: 'group', label: '分组', numeric: false },
  { key: 'amount', label: '应补缴金额', numeric: true },
  { key: 'arrears_months', label: '应补缴月份', numeric: true },
  { key: 'billing_count', label: '计费个数', numeric: true },
  { key: 'billing_start', label: '计费月份（移动合同次月）', numeric: false },
  { key: 'writeoff_month', label: '销账月份', numeric: false },
  { key: 'monthly_due', label: '每月应交额', numeric: true },
  { key: 'due_months', label: '应缴月份', numeric: true },
  { key: 'writeoff_amount', label: '销账金额', numeric: true },
  { key: 'waived_amount', label: '减免金额', numeric: true },
  { key: 'cumulative_amount', label: '累计金额', numeric: true },
  { key: 'paid_months', label: '已缴月份', numeric: true },
  { key: 'unwritten_paid', label: '补缴未销账', numeric: true },
  { key: 'central_school', label: '中心校', numeric: false },
  { key: 'sequence', label: '序号', numeric: true },
]

const regionOptions = computed(() => [{ label: '全部', value: '' }, ...section.options.regions.map(v => ({ label: v, value: v }))])
const groupOptions = computed(() => [{ label: '全部', value: '' }, ...section.options.groups.map(v => ({ label: v, value: v }))])
const totalPages = computed(() => Math.max(1, Math.ceil((section.total || 0) / (section.size || 20))))

function displayCell(value) {
  return value === null || value === undefined || value === '' ? '' : String(value)
}

function dirOf(key) {
  return section.sortKey === key ? section.sortDir : ''
}

/** 显式提交：draft → submitted，页码回第 1 页，然后才发请求。 */
function submit() {
  commitDraft(section)
  section.page = 1
  ctx.refresh()
}

/** 重置：draft 与 submitted 全清、恢复全量、排序回默认「应补缴金额」降序（与进入页面时一致）。 */
function reset() {
  resetDraftPair(section)
  section.page = 1
  section.sortKey = 'amount'
  section.sortDir = 'desc'
  ctx.refresh()
}

/** 三态循环 ""→asc→desc→""；表头即时重绘；全量排序后分页、页码回第 1 页。 */
function toggleSort(column) {
  if (section.sortKey !== column.key) {
    section.sortKey = column.key
    section.sortDir = 'asc'
  } else {
    const next = nextSortDir(section.sortDir)
    section.sortDir = next
    if (!next) section.sortKey = ''
  }
  section.page = 1
  ctx.refresh()
}

function changePage(delta) {
  const target = section.page + delta
  if (target < 1 || target > totalPages.value) return
  section.page = target
  ctx.refresh()
}
</script>
