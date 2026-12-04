<template>
  <div>
    <div class="jc-ar-head">
      <div>
        <div class="jc-ar-crumb">运营项目 › 项目总览 › 一键报警 › 欠款维护 › 催收进度 › 数据表 › {{ section.taskTitle }}</div>
        <h1 class="jc-ar-title">{{ section.taskTitle }}<span v-if="section.sheetName"> · {{ section.sheetName }}</span></h1>
      </div>
    </div>

    <ArrearsActions page="F" :op="op" :task-id="taskId" />

    <div class="jc-ar-toolbar">
      <el-input v-model="section.draft.keyword"
                placeholder="按本表任意列内容模糊查询（县区 / 账户名称 / 产品码 / 沟通情况等）" clearable
                style="width: 360px" aria-label="查询" @keyup.enter="submit" />
      <!-- 县区 / 催收状态按实际表头列名动态定位，选项取本表数据去重值；列不存在时不渲染，避免死控件 -->
      <label v-if="countyColumnIndex >= 0" class="jc-ar-field">县区
        <el-select v-model="section.draft.county" style="width: 110px" aria-label="县区">
          <el-option v-for="item in countyOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
      </label>
      <label v-if="statusColumnIndex >= 0" class="jc-ar-field">催收状态
        <el-select v-model="section.draft.collectStatus" style="width: 130px" aria-label="催收状态">
          <el-option v-for="item in statusOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
      </label>
      <el-button type="primary" size="small" @click="submit">查询</el-button>
      <el-button size="small" @click="reset">重置</el-button>
    </div>

    <div class="jc-ar-grid-wrap" v-loading="section.loading">
      <table class="jc-arrears-grid">
        <thead>
          <tr>
            <th v-for="(column, index) in section.columns" :key="column.key"
                :title="`第 ${index + 1} 列`"
                :aria-sort="column.numeric && section.rows.length ? ariaSort(dirOf(column.key)) : undefined"
                :class="column.numeric && section.rows.length ? sortClass(dirOf(column.key)) : ''">
              <button v-if="column.numeric && section.rows.length" type="button" class="jc-ar-sort-btn"
                      :aria-label="`${column.label}，${sortBadge(dirOf(column.key))}`"
                      @click="toggleSort(column)">
                {{ column.label }} <span class="jc-ar-sort-badge">{{ sortBadge(dirOf(column.key)) }}</span>
              </button>
              <span v-else>{{ column.label }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, rowIndex) in displayedRows" :key="rowIndex">
            <td v-for="(column, columnIndex) in section.columns" :key="column.key"
                :class="column.numeric ? 'jc-ar-num' : ''">{{ displayCell(row[columnIndex]) }}</td>
          </tr>
        </tbody>
      </table>
      <div v-if="!displayedRows.length && !section.loading" class="jc-ar-empty">
        <el-empty :description="emptyDescription" :image-size="80" />
      </div>
    </div>
    <p class="jc-ar-f-note">本页为只读数据列表：不提供单元格编辑 / 保存 / 同步，不允许新增或删除行列，公式单元格只显示计算后的最终值；不分页，全部记录一页显示到底。</p>
  </div>
</template>

<script setup>
import { computed, inject } from 'vue'
import { ariaSort, sortBadge, sortClass, nextSortDir, commitDraft, sortRows, arrearsAmountColumn } from './useArrears'
import ArrearsActions from './ArrearsActions.vue'

const props = defineProps({
  op: { type: String, default: 'telecom' },
  taskId: { type: [Number, String], default: null },
  sheetIndex: { type: [Number, String], default: null },
})
const ctx = inject('arrearsWorkspace')
const section = ctx.state.sheet

/** 动态表头：按列名定位「县区」「催收状态」列（移动表状态列叫「追回情况」），零硬编码列序号。 */
const countyColumnIndex = computed(() => section.columns.findIndex(c => /县区|区域/.test(String(c.label || ''))))
const statusColumnIndex = computed(() => section.columns.findIndex(c => /催收状态|追回情况/.test(String(c.label || ''))))

/** 下拉选项取本表该列实际值的去重排序结果，恒带「全部」；基于后端返回的 rows，不被本地筛选缩小。 */
function distinctOptions(index) {
  if (index < 0) return [{ label: '全部', value: '' }]
  const values = new Set()
  for (const row of section.rows) {
    const text = String(row[index] ?? '').trim()
    if (text) values.add(text)
  }
  return [{ label: '全部', value: '' },
    ...[...values].sort((a, b) => a.localeCompare(b, 'zh-CN')).map(v => ({ label: v, value: v }))]
}
const countyOptions = computed(() => distinctOptions(countyColumnIndex.value))
const statusOptions = computed(() => distinctOptions(statusColumnIndex.value))

/** 先按已提交的「县区 / 催收状态」本地过滤（后端已按关键词过滤），再全量排序，一页展示到底。 */
const displayedRows = computed(() => {
  const county = section.submitted.county || ''
  const status = section.submitted.collectStatus || ''
  const ci = countyColumnIndex.value, si = statusColumnIndex.value
  let rows = section.rows
  if ((ci >= 0 && county) || (si >= 0 && status)) {
    rows = rows.filter(row => {
      const countyOk = !county || ci < 0 || String(row[ci] ?? '').trim() === county
      const statusOk = !status || si < 0 || String(row[si] ?? '').trim() === status
      return countyOk && statusOk
    })
  }
  const index = section.columns.findIndex(column => column.key === section.sortKey)
  if (index < 0 || !section.sortDir) return rows
  return sortRows(rows, index, section.sortDir)
})

const emptyDescription = computed(() => (
  (section.submitted.keyword || section.submitted.county || section.submitted.collectStatus)
    ? '当前查询条件下无匹配记录' : '暂无数据（该 sheet 仅有表头）'
))

function displayCell(value) {
  return value === null || value === undefined || value === '' ? '' : String(value)
}

function dirOf(key) {
  return section.sortKey === key ? section.sortDir : ''
}

/** 显式提交：draft → submitted 后才发起只读请求；输入过程不发任何请求。 */
function submit() {
  commitDraft(section)
  ctx.refresh()
}

/** 重置：清空全部条件、恢复全量、排序回默认「欠费金额」降序（与进入页面时一致）。 */
function reset() {
  section.draft = { keyword: '', county: '', collectStatus: '' }
  section.submitted = { keyword: '', county: '', collectStatus: '' }
  const target = arrearsAmountColumn(section.columns)
  section.sortKey = target ? target.key : ''
  section.sortDir = target ? 'desc' : ''
  ctx.refresh()
}

/** 三态循环；纯本地重排，不触发请求、不改动任何数据（只读契约）。 */
function toggleSort(column) {
  if (section.sortKey !== column.key) {
    section.sortKey = column.key
    section.sortDir = 'asc'
  } else {
    const next = nextSortDir(section.sortDir)
    section.sortDir = next
    if (!next) section.sortKey = ''
  }
}
</script>
