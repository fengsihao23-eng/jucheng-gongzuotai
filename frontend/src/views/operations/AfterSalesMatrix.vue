<template>
  <section class="matrix">
    <header>
      <div>
        <h3>各月问题明细</h3>
        <p>点击行列标题或数字可联动上方图表</p>
      </div>
      <div class="controls">
        <span class="legend">少 <i v-for="color in colors" :key="color" :style="{ backgroundColor: color }" /> 多</span>
        <el-radio-group v-model="mode" size="small" aria-label="明细显示方式">
          <el-radio-button value="count">条数</el-radio-button>
          <el-radio-button value="share">月内占比</el-radio-button>
        </el-radio-group>
      </div>
    </header>
    <div class="scroll" tabindex="0" role="region" aria-label="月度数据，可左右滚动">
      <table aria-label="跳绳问题年度和月度汇总" :class="{ ratios: mode === 'share' }">
        <thead>
          <tr>
            <th scope="col">序号 · 问题类别</th>
            <th v-for="m in 12" :key="m" scope="col" :class="{ active: month === m }">
              <button :aria-pressed="month === m" @click="emit('month', m)">{{ m }}月</button>
            </th>
            <th scope="col">全年</th>
            <th scope="col">年占比</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.label" :class="{ chosen: categoryId === row.label }">
            <th scope="row">
              <button :aria-pressed="categoryId === row.label" @click="emit('category', row)">
                <span class="number">{{ String(row.index).padStart(2, '0') }}</span>
                <span>{{ row.name }}<small v-if="row.name !== row.label">{{ row.label.slice(row.name.length) }}</small></span>
              </button>
            </th>
            <td v-for="(value, i) in row.values" :key="i" :class="{ selected: month === i + 1 }" :data-month="(i + 1) + '月'">
              <button :style="heat(value, i)" :aria-pressed="month === i + 1 && categoryId === row.label"
                :aria-label="describe(row, i)" :title="describe(row, i)" @click="emit('cell', row, i + 1)">
                {{ mode === 'count' ? thousands(value) : percent(share(value, i)) }}
              </button>
            </td>
            <td class="total">{{ thousands(row.total) }}</td>
            <td>{{ percent(row.share) }}</td>
          </tr>
        </tbody>
        <tfoot>
          <tr>
            <th scope="row">月度合计（条）</th>
            <td v-for="(value, i) in report.monthly" :key="i" :class="{ active: month === i + 1 }" :data-month="(i + 1) + '月'">
              <button @click="emit('month', i + 1)">{{ thousands(value) }}</button>
            </td>
            <td class="total">{{ thousands(report.total) }}</td>
            <td>100%</td>
          </tr>
        </tfoot>
      </table>
    </div>
    <p>年占比沿用企微原表，逐项四舍五入后相加可能略有差异。月内占比按该类条数除以当月合计计算。</p>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { percent, thousands } from '@/utils/format'
const props = defineProps({ rows: Array, report: Object, month: Number, categoryId: String })
const emit = defineEmits(['month', 'category', 'cell'])
const mode = ref('count')
const colors = ['#f5f7fa', '#e2eaf8', '#c2d3ee', '#91afd9', '#4668a5', '#1b3275']
const max = computed(() => Math.max(...props.rows.flatMap(row => row.values)))
function share(value, i) {
  const total = props.report.monthly[i]
  return total ? value / total : null
}
function heat(value, i) {
  const intensity = mode.value === 'count' ? value / max.value : share(value, i)
  const level = value ? Math.max(1, Math.ceil(Math.sqrt(intensity) * (colors.length - 1))) : 0
  return { backgroundColor: colors[level], color: level >= 4 ? 'white' : level ? '#152e5f' : '#737f92' }
}
function describe(row, i) {
  const n = row.values[i]
  return (i + 1) + '月 · ' + row.label + ' · ' + n + ' 条 · 占当月 ' + percent(share(n, i))
}
</script>

<style scoped>
.matrix { min-width: 0; }
header, .controls, .legend { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
header { justify-content: space-between; margin: 4px 0 12px; }
h3 { margin: 0; font-size: 16px; }
p, .legend { font-size: 12px; line-height: 1.6; color: #687385; margin: 8px 0 0; }
header p { margin-top: 3px; }
.legend { gap: 3px; margin: 0; }
.legend i { width: 15px; height: 10px; border-radius: 2px; }
.scroll { max-width: 100%; overflow-x: auto; border: 1px solid var(--jc-line); border-radius: 9px; }
table { width: 100%; min-width: 900px; border-spacing: 0; table-layout: fixed; font-size: 12px; text-align: center; }
table.ratios { min-width: 1050px; }
td, th { padding: 3px 2px; border-bottom: 1px solid #f0f1f4; }
th:first-child { text-align: left; position: sticky; left: 0; width: 22%; padding: 5px 10px; z-index: 1; background: white; }
th:nth-last-child(2) { width: 64px; }
th:last-child { width: 68px; }
thead th, thead th:first-child, tfoot td, tfoot th:first-child { background: #f6f7fa; color: #485673; font-weight: 600; }
tfoot td, tfoot th { border: 0; font-size: 13px; }
button { display: block; width: 100%; min-height: 32px; padding: 0; border: 0; background: transparent; border-radius: 5px; font: inherit; color: inherit; cursor: pointer; }
tbody th button { display: flex; align-items: center; gap: 8px; text-align: left; line-height: 1.45; padding-block: 3px; }
.number { font-weight: 400; color: #758297; font-size: 11px; }
small { display: block; color: #6b7688; font-size: 11px; font-weight: 400; }
.total { color: var(--jc-brand); font-weight: 700; background: #f7f9fd; }
.active, .chosen th:first-child { background: var(--jc-brand-50); color: var(--jc-brand); }
.selected button, .chosen td button { box-shadow: inset 0 0 0 1px #839cc8; }
td button[aria-pressed=true], button:hover, button:focus-visible { outline: 2px solid var(--jc-brand); outline-offset: -1px; }
td button[aria-pressed=true] { box-shadow: inset 0 0 0 3px white; }
@media (max-width: 700px) {
  .scroll { border: none; }
  table, table.ratios, tbody, tfoot { display: block; min-width: 0; }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  tr { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); border: 1px solid var(--jc-line); border-radius: 8px; padding: 6px; margin-bottom: 10px; }
  .chosen { border-color: var(--jc-brand); }
  th:first-child { position: static; grid-column: 1 / -1; width: auto; padding: 4px; border-radius: 5px; }
  td, th { border: 0; padding: 3px 1px; }
  td[data-month]::before { content: attr(data-month); display: block; padding: 3px 0; color: #596a83; font-size: 11px; }
  td button { min-height: 34px; font-size: 12px; }
  .ratios td button { font-size: 11px; }
  td:nth-last-child(-n+2) { grid-column: span 3; padding-block: 6px; border-radius: 4px; background: #f6f7fa; margin-top: 4px; }
  .total::before { content: '全年 '; }
  td:last-child::before { content: '年占比 '; }
  tfoot td { background: white; }
  tfoot td.active { background: var(--jc-brand-50); }
}
</style>
