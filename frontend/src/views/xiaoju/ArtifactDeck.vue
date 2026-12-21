<!-- 小聚旗舰可视化交付工件墙：交互式 ECharts 图表（形态热切 + PNG导出 + 全屏放大）与 KPI + 可搜索/导出 CSV 报表 -->
<template>
  <div v-if="artifacts?.length" class="art-deck">
    <section
      v-for="art in artifacts"
      :key="art.id"
      :id="preview ? undefined : 'artifact-' + art.id"
      class="art-card"
      :class="`art-${art.type}`"
    >
      <!-- 图表工件 -->
      <template v-if="art.type === 'chart'">
        <header class="art-hd">
          <div class="art-meta">
            <span class="art-badge chart">交互式图表</span>
            <div class="art-titles">
              <h4>{{ art.title }}</h4>
              <small v-if="art.subtitle || art.unit">{{ [art.subtitle, art.unit ? `单位：${art.unit}` : ''].filter(Boolean).join(' · ') }}</small>
            </div>
          </div>
          <div class="art-ops">
            <div v-if="art.chartType !== 'pie'" class="chart-modes" role="group" aria-label="切换图表形态">
              <button
                v-for="m in CHART_MODES"
                :key="m.value"
                type="button"
                class="mode-btn"
                :class="{ active: effectiveType(art) === m.value }"
                @click="chartModes[art.id] = m.value"
              >
                {{ m.label }}
              </button>
            </div>
            <button type="button" class="op-btn" title="保存高清 PNG 图表" @click="exportPng(art)">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5v9M6.5 9l3.5 3.5L13.5 9M4 14.5v2h12v-2" /></svg>
              <span>PNG</span>
            </button>
            <button type="button" class="op-btn" title="全屏放大查看" @click="zoomedChart = art">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8V4h4M16 8V4h-4M4 12v4h4M16 12v4h-4" /></svg>
            </button>
          </div>
        </header>
        <div class="art-chart-body">
          <Chart
            :ref="(el) => setChartRef(art.id, el)"
            :option="buildChartOption(art, effectiveType(art))"
            :height="compact ? '230px' : '290px'"
          />
        </div>
      </template>

      <!-- 结构化 KPI + CSV 报表工件 -->
      <template v-else-if="art.type === 'table'">
        <header class="art-hd">
          <div class="art-meta">
            <span class="art-badge table">数据报表</span>
            <div class="art-titles">
              <h4>{{ art.title }}</h4>
              <small>{{ art.subtitle ? `${art.subtitle} · ` : '' }}共 {{ (art.rows || []).length }} 条记录</small>
            </div>
          </div>
          <div class="art-ops">
            <input
              v-if="(art.rows || []).length > 6"
              v-model="tableFilters[art.id]"
              class="tbl-filter"
              placeholder="筛选关键词…"
              aria-label="筛选报表行"
            />
            <button type="button" class="op-btn" title="复制为表格数据" @click="copyTable(art)">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.4"><rect x="7" y="7" width="9" height="10" rx="2" /><path d="M12 7V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2" /></svg>
              <span>复制</span>
            </button>
            <button type="button" class="op-btn primary" title="导出 CSV 表格（Excel 直接打开）" @click="exportCsv(art)">
              <svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5v9M6.5 9l3.5 3.5L13.5 9M4 14.5v2h12v-2" /></svg>
              <span>导出 CSV</span>
            </button>
          </div>
        </header>

        <div v-if="art.kpis?.length" class="kpi-strip">
          <div v-for="(k, ki) in art.kpis" :key="ki" class="kpi-tile" :class="`tone-${k.tone || 'default'}`">
            <span class="kpi-lbl">{{ k.label }}</span>
            <strong class="kpi-val jc-num">{{ k.value }}</strong>
          </div>
        </div>

        <div class="art-tbl-wrap" tabindex="0" role="region" :aria-label="`${art.title} 报表数据`">
          <table class="art-tbl">
            <thead>
              <tr>
                <th class="idx-col">#</th>
                <th
                  v-for="col in art.columns || []"
                  :key="col.key"
                  :style="{ textAlign: col.align || 'left' }"
                >
                  {{ col.title }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, ri) in visibleRows(art)" :key="ri">
                <td class="idx-col jc-num">{{ ri + 1 }}</td>
                <td
                  v-for="col in art.columns || []"
                  :key="col.key"
                  :style="{ textAlign: col.align || (typeof row[col.key] === 'number' ? 'right' : 'left') }"
                  :class="{ 'jc-num': typeof row[col.key] === 'number' }"
                >
                  {{ formatCell(row[col.key]) }}
                </td>
              </tr>
              <tr v-if="!filteredRows(art).length">
                <td :colspan="(art.columns?.length || 0) + 1" class="tbl-empty">没有符合筛选条件的记录</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="filteredRows(art).length > 12 && !tableExpanded[art.id]" class="tbl-more">
          <button type="button" @click="tableExpanded[art.id] = true">
            展开全部 {{ filteredRows(art).length }} 条记录
          </button>
        </div>
      </template>
    </section>

    <!-- 图表全屏放大弹窗 -->
    <el-dialog
      v-model="zoomVisible"
      :title="zoomedChart?.title || '图表详情'"
      width="min(960px, calc(100vw - 24px))"
      align-center
      append-to-body
    >
      <div v-if="zoomedChart" class="zoom-wrap">
        <div class="zoom-sub">
          <span v-if="zoomedChart.subtitle">{{ zoomedChart.subtitle }}</span>
          <span v-if="zoomedChart.unit">单位：{{ zoomedChart.unit }}</span>
          <span class="sp" />
          <el-button size="small" @click="exportPng(zoomedChart)">下载高清 PNG</el-button>
        </div>
        <Chart :option="buildChartOption(zoomedChart, effectiveType(zoomedChart))" height="460px" />
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import Chart from '@/components/Chart.vue'

defineProps({
  artifacts: { type: Array, default: () => [] },
  compact: Boolean,
  preview: Boolean,
})

const CHART_MODES = [
  { value: 'bar', label: '柱状' },
  { value: 'line', label: '折线' },
  { value: 'horizontal_bar', label: '排行' },
]
const PALETTE = ['#1b3275', '#2f6b4f', '#b0894f', '#4a6382', '#9a5b4a', '#5d7f73', '#7d8aa6', '#c9b48a']

const chartModes = reactive({})
const tableFilters = reactive({})
const tableExpanded = reactive({})
const chartRefs = new Map()
const zoomedChart = ref(null)

const zoomVisible = computed({
  get: () => Boolean(zoomedChart.value),
  set: (v) => { if (!v) zoomedChart.value = null },
})

function setChartRef(id, el) {
  if (el) chartRefs.set(id, el)
  else chartRefs.delete(id)
}

function effectiveType(art) {
  return chartModes[art.id] || art.chartType || 'bar'
}

function formatNum(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v ?? '')
  return n.toLocaleString('zh-CN', { maximumFractionDigits: 2 })
}

function formatCell(v) {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'number') return formatNum(v)
  return String(v)
}

function buildChartOption(art, chartType) {
  const categories = art.categories || []
  const series = art.series || []
  const unit = art.unit || ''

  if (chartType === 'pie') {
    const first = series[0]?.data || []
    return {
      color: PALETTE,
      tooltip: {
        renderMode: 'richText',
        trigger: 'item',
        formatter: (p) => `${p.name}\n${formatNum(p.value)}${unit}（${p.percent}%）`,
      },
      legend: { bottom: 0, textStyle: { color: '#4a4d55', fontSize: 12 } },
      series: [{
        name: series[0]?.name || art.title,
        type: 'pie',
        radius: ['42%', '70%'],
        center: ['50%', '44%'],
        itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 2 },
        label: { color: '#4a4d55', fontSize: 11.5, formatter: '{b}: {d}%' },
        data: categories.map((name, idx) => ({ name, value: first[idx] == null ? null : Number(first[idx]) })),
      }],
    }
  }

  const isHorizontal = chartType === 'horizontal_bar'
  const isLine = chartType === 'line'

  return {
    color: PALETTE,
    tooltip: {
      renderMode: 'richText',
      trigger: 'axis',
      axisPointer: { type: isLine ? 'line' : 'shadow' },
      valueFormatter: (val) => `${formatNum(val)}${unit}`,
    },
    legend: series.length > 1 ? { top: 0, textStyle: { color: '#4a4d55', fontSize: 12 } } : undefined,
    grid: {
      top: series.length > 1 ? 36 : 20,
      left: isHorizontal ? 108 : 54,
      right: 22,
      bottom: categories.length > 6 && !isHorizontal ? 46 : 30,
    },
    xAxis: isHorizontal
      ? { type: 'value', axisLabel: { color: '#7b7e86', fontSize: 11, formatter: (v) => `${formatNum(v)}${unit}` }, splitLine: { lineStyle: { color: '#efece5' } } }
      : { type: 'category', data: categories, axisLabel: { color: '#4a4d55', fontSize: 11.5, interval: 0, rotate: categories.length > 6 ? 20 : 0 }, axisLine: { lineStyle: { color: '#e6e2d9' } } },
    yAxis: isHorizontal
      ? { type: 'category', data: categories, axisLabel: { color: '#4a4d55', fontSize: 12, width: 96, overflow: 'truncate' }, axisLine: { lineStyle: { color: '#e6e2d9' } } }
      : { type: 'value', axisLabel: { color: '#7b7e86', fontSize: 11, formatter: (v) => `${formatNum(v)}${unit}` }, splitLine: { lineStyle: { color: '#efece5' } } },
    series: series.map((s) => ({
      name: s.name,
      type: isLine ? 'line' : 'bar',
      smooth: isLine,
      barMaxWidth: 34,
      symbolSize: isLine ? 6 : undefined,
      itemStyle: isLine ? undefined : { borderRadius: isHorizontal ? [0, 5, 5, 0] : [5, 5, 0, 0] },
      areaStyle: isLine ? { opacity: 0.14 } : undefined,
      data: (s.data || []).map((v) => v == null ? null : Number(v)),
    })),
  }
}

function exportPng(art) {
  const instance = chartRefs.get(art.id)?.getInstance?.()
  if (!instance) return
  try {
    const url = instance.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: '#ffffff' })
    const a = document.createElement('a')
    a.href = url
    a.download = `${(art.title || '小聚图表').replace(/[\\/:*?"<>|]/g, '_')}.png`
    a.click()
  } catch {
    ElMessage.warning('图片导出失败，请重试')
  }
}

function filteredRows(art) {
  const rows = art.rows || []
  const kw = (tableFilters[art.id] || '').trim().toLowerCase()
  if (!kw) return rows
  return rows.filter((r) => Object.values(r).some((v) => String(v ?? '').toLowerCase().includes(kw)))
}

function visibleRows(art) {
  const list = filteredRows(art)
  return tableExpanded[art.id] ? list : list.slice(0, 12)
}

function exportCsv(art) {
  const cols = art.columns || []
  const rows = filteredRows(art)
  const esc = (v) => {
    const raw = String(v ?? '')
    const text = typeof v === 'string' && /^[\s]*[=+@-]/.test(raw) && !/^[+-]?\d+(?:\.\d+)?$/.test(raw) ? "'" + raw : raw
    return '"' + text.replace(/"/g, '""') + '"'
  }
  const header = cols.map((c) => esc(c.title)).join(',')
  const body = rows.map((r) => cols.map((c) => esc(r[c.key] ?? '')).join(',')).join('\r\n')
  const blob = new Blob(['\uFEFF' + header + '\r\n' + body], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${(art.title || '小聚报表').replace(/[\\/:*?"<>|]/g, '_')}.csv`
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

async function copyTable(art) {
  const cols = art.columns || []
  const rows = filteredRows(art)
  const lines = [
    cols.map((c) => c.title).join('\t'),
    ...rows.map((r) => cols.map((c) => String(r[c.key] ?? '').replace(/\s*\n\s*/g, ' ')).join('\t')),
  ]
  try {
    await navigator.clipboard.writeText(lines.join('\n'))
    ElMessage.success('已复制表格数据，可直接粘贴至 Excel')
  } catch {
    ElMessage.warning('复制失败，请使用导出 CSV')
  }
}
</script>

<style scoped>
.art-deck {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin: 14px 0 18px;
}
.art-card {
  border: 1px solid var(--jc-line);
  border-radius: 14px;
  background: var(--jc-surface);
  box-shadow: 0 2px 10px rgba(27, 50, 117, .04);
  overflow: hidden;
}
.art-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  padding: 12px 15px;
  background: linear-gradient(180deg, #faf9f6, #ffffff);
  border-bottom: 1px solid var(--jc-line-2);
}
.art-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
  flex: 1;
}
.art-badge {
  flex-shrink: 0;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
}
.art-badge.chart { background: var(--jc-brand-50); color: var(--jc-brand); }
.art-badge.table { background: var(--jc-up-bg); color: var(--jc-up); }
.art-titles { min-width: 0; }
.art-titles h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--jc-ink);
  line-height: 1.35;
}
.art-titles small {
  display: block;
  margin-top: 2px;
  color: var(--jc-ink-3);
  font-size: 11.5px;
}
.art-ops {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.chart-modes {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--jc-line);
  border-radius: 8px;
  background: var(--jc-surface-2);
}
.mode-btn {
  padding: 3px 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--jc-ink-3);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.mode-btn.active {
  background: var(--jc-surface);
  color: var(--jc-brand);
  font-weight: 500;
  box-shadow: 0 1px 2px rgba(20, 24, 40, .08);
}
.op-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 27px;
  padding: 0 9px;
  border: 1px solid var(--jc-line);
  border-radius: 7px;
  background: var(--jc-surface);
  color: var(--jc-ink-2);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.op-btn:hover { border-color: var(--jc-brand); color: var(--jc-brand); }
.op-btn.primary { background: var(--jc-brand); border-color: var(--jc-brand); color: #fff; }
.op-btn.primary:hover { background: var(--jc-brand-600); color: #fff; }
.art-chart-body { padding: 12px 14px 10px; }

.kpi-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 10px;
  padding: 12px 15px;
  background: var(--jc-surface-2);
  border-bottom: 1px solid var(--jc-line-2);
}
.kpi-tile {
  padding: 9px 12px;
  border-radius: 10px;
  background: var(--jc-surface);
  border: 1px solid var(--jc-line-2);
}
.kpi-lbl { display: block; font-size: 11.5px; color: var(--jc-ink-3); }
.kpi-val { display: block; margin-top: 3px; font-size: 17px; font-weight: 600; color: var(--jc-brand); }
.kpi-tile.tone-up .kpi-val { color: var(--jc-up); }
.kpi-tile.tone-warn .kpi-val { color: var(--jc-warn); }
.kpi-tile.tone-down .kpi-val { color: var(--jc-down); }

.tbl-filter {
  height: 27px;
  width: 132px;
  padding: 0 8px;
  border: 1px solid var(--jc-line);
  border-radius: 7px;
  background: var(--jc-surface);
  color: var(--jc-ink);
  font: inherit;
  font-size: 12px;
  outline: none;
}
.tbl-filter:focus { border-color: var(--jc-brand); }

.art-tbl-wrap {
  width: 100%;
  overflow-x: auto;
  scrollbar-width: thin;
}
.art-tbl {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.art-tbl th, .art-tbl td {
  padding: 9px 12px;
  border-bottom: 1px solid var(--jc-line-2);
  white-space: nowrap;
}
.art-tbl th {
  background: #faf9f6;
  color: var(--jc-ink-3);
  font-weight: 500;
  font-size: 12px;
}
.art-tbl tbody tr:hover { background: #f8f9fc; }
.idx-col { width: 38px; color: var(--jc-ink-4); text-align: center !important; }
.tbl-empty { text-align: center; color: var(--jc-ink-3); padding: 20px; }
.tbl-more {
  padding: 8px;
  text-align: center;
  border-top: 1px solid var(--jc-line-2);
  background: var(--jc-surface-2);
}
.tbl-more button {
  border: 0;
  background: transparent;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.zoom-sub {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
  color: var(--jc-ink-3);
  font-size: 12.5px;
}
.zoom-sub .sp { flex: 1; }
.art-card { container-type: inline-size; }
@container (max-width: 520px) {
  .art-meta { flex-basis: 100%; }
  .art-hd { padding: 12px; }
  .art-ops { flex-wrap: wrap; }
  .art-titles small { overflow-wrap: anywhere; }
  .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
