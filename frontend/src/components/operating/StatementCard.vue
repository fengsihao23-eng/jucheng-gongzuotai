<template>
  <article class="statement">
    <h2>{{ title }}</h2>
    <div class="sheet-scroll" role="region" aria-label="项目经营数据动态分析表" tabindex="0">
      <table ref="sheet" :aria-label="title">
        <thead>
          <tr>
            <th v-for="text in first" :key="text" rowspan="2" scope="col">{{ text }}</th>
            <th colspan="3" scope="colgroup">成本</th>
            <th colspan="8" scope="colgroup">费用</th>
            <th v-if="hasAdjustment" rowspan="2" scope="col">利润调整</th>
            <th rowspan="2" scope="col">利润</th>
          </tr>
          <tr>
            <th v-for="key in breakdown" :key="key" scope="col" :class="{ tax: key === 'tax' }">
              <small v-if="['tea_wine', 'bonus'].includes(key)">其中</small>{{ key === 'other_cost' ? '其他' : metrics[key] }}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in [...report.rows, report.total]" :key="row.month || 'total'" :class="{ total: !row.month }">
            <th scope="row">{{ row.month ? row.month + '月' : '合计' }}</th>
            <td v-for="key in columns" :key="key"
                :class="{ pale: ['contract', 'invoiced', 'profit'].includes(key), loss: key === 'profit' && Number(row[key]) < 0,
                          missing: row[key] == null, sub: ['tea_wine', 'bonus'].includes(key) }">
              {{ yuanAmount(row[key]) }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </article>
</template>

<script setup>
import { computed, ref } from 'vue'
import { yuanAmount } from '@/utils/format'

const props = defineProps({ report: { type: Object, required: true }, metrics: Object })
const sheet = ref(null)
const title = computed(() => {
  const { project, year } = props.report
  const suffix = project.name.endsWith('项目') || project.group === '独立合同' ? '' : '项目'
  return year + '年' + project.name + suffix + '-经营数据动态分析表'
})
const first = ['月份', '合同金额', '已开票金额', '已收金额', '未收金额']
const breakdown = ['equipment', 'other_cost', 'payroll', 'traffic', 'meals', 'courier', 'entertainment', 'tea_wine', 'project_expense', 'bonus', 'tax']
const hasAdjustment = computed(() => props.report.rows.some(row => Number(row.profit_adjustment || 0) !== 0))
const columns = computed(() => ['contract', 'invoiced', 'received', 'unreceived', ...breakdown,
  ...(hasAdjustment.value ? ['profit_adjustment'] : []), 'profit'])

// The exported card uses the full table, even when a narrow screen shows only part of it.
function save() {
  const table = sheet.value
  const canvas = document.createElement('canvas')
  const width = table.offsetWidth + 48
  canvas.width = width * 2
  canvas.height = (table.offsetHeight + 94) * 2
  const ctx = canvas.getContext('2d')
  ctx.scale(2, 2)
  ctx.fillStyle = 'white'
  ctx.fillRect(0, 0, canvas.width, canvas.height)
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  ctx.fillStyle = '#10252e'
  ctx.font = 'bold 23px "Microsoft YaHei", sans-serif'
  ctx.fillText(title.value, width / 2, 37, width - 48)
  const origin = table.getBoundingClientRect()
  for (const row of table.rows) {
    for (const cell of row.cells) {
      const rect = cell.getBoundingClientRect()
      const style = getComputedStyle(cell)
      // Ignore the sticky month column's visual position when the sheet is scrolled.
      const x = cell.scope === 'row' || cell === table.rows[0].cells[0] ? 24 : 24 + rect.left - origin.left
      const y = 68 + rect.top - origin.top
      ctx.fillStyle = style.backgroundColor
      ctx.fillRect(x, y, rect.width, rect.height)
      ctx.strokeStyle = '#8dcfd8'
      ctx.strokeRect(x, y, rect.width, rect.height)
      ctx.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily
      ctx.fillStyle = style.color
      ctx.textAlign = cell.tagName === 'TD' ? 'right' : 'center'
      ctx.fillText(cell.textContent.trim(), x + (cell.tagName === 'TD' ? rect.width - 7 : rect.width / 2),
        y + rect.height / 2, rect.width - 6)
    }
  }
  canvas.toBlob(blob => {
    if (!blob) return
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = title.value.slice(0, 72) + '.png'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 1500)
  })
}
defineExpose({ save })
</script>

<style scoped>
.statement { min-width: 0; padding: 4px 0; background: #fff; color: #122332; }
h2 { text-align: center; font-size: clamp(17px, 1.5vw, 23px); line-height: 1.45; margin: 6px 0 15px; overflow-wrap: anywhere; }
.sheet-scroll { max-width: 100%; overflow-x: auto; }
table { border-spacing: 0; border: 1px solid #82cbd6; border-width: 1px 0 0 1px; min-width: 1390px; width: 100%; white-space: nowrap; font: 13px/1.35 Arial, var(--jc-font); font-variant-numeric: tabular-nums; }
th, td { padding: 0 7px; height: 34px; text-align: right; border: 1px solid #9bdbe3; border-width: 0 1px 1px 0; background: #fff; }
th { text-align: center; font-weight: 600; }
thead th { color: white; background: #108b9f; background-image: linear-gradient(170deg,#19a4b4,#08788e); border-color: #61c3d1; height: 31px; padding: 0 6px; }
thead th.tax { color: #ffeded; background: #09788c; }
small { font-size: 10px; margin-right: 2px; font-weight: 400; }
tbody th, .pale { background: #e1f8fa; }
tbody th, thead tr:first-child th:first-child { position: sticky; left: 0; z-index: 1; }
.sub { color: #506576; }
.loss { color: #a1382c; }
.missing { color: #7a939b; }
tbody tr:hover > * { background: #f0f8fc; }
tr.total > * { background: #ccf0f3; border-top: 1px solid #65bcc7; height: 37px; font-weight: 700; }
</style>
