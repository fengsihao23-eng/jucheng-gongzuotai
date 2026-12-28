<template>
  <div v-if="items.length" class="art-deck">
    <section v-for="art in items" :key="art.id" :id="preview ? undefined : 'artifact-' + art.id"
      class="art-card" :class="'art-' + art.type">
      <header class="art-hd">
        <div class="art-meta" :class="{ clickable: art.isHtml && !preview && x?.previewArtifact }" @click="art.isHtml && !preview && x?.previewArtifact?.(art)">
          <span class="art-badge" :class="art.type">{{ art.isHtml ? 'HTML 交互简报' : art.chart ? '交互式图表' : '数据报表' }}</span>
          <div class="art-titles">
            <h4>{{ art.title || (art.isHtml ? '交互式简报' : '数据报表') }}</h4>
            <small v-if="art.subtitle || art.unit">{{ [art.subtitle, art.unit ? '单位：' + art.unit : ''].filter(Boolean).join(' · ') }}</small>
          </div>
        </div>
        <div v-if="art.isHtml" class="art-ops">
          <button v-if="!preview && x?.previewArtifact" type="button" class="op-btn primary" title="在右侧分屏预览" @click="x.previewArtifact(art)">
            <el-icon><Monitor /></el-icon>分屏预览
          </button>
          <button type="button" class="op-btn" title="打印或另存为 PDF" @click="printHtml(art)">
            <el-icon><Printer /></el-icon>打印 / PDF
          </button>
          <button type="button" class="op-btn" title="下载 .html 源码" @click="exportHtml(art)">
            <el-icon><Download /></el-icon>.html
          </button>
          <button type="button" class="op-btn" title="全屏放大查看" aria-label="全屏放大查看" @click="zoomedHtmlId = art.id">
            <el-icon><FullScreen /></el-icon>
          </button>
        </div>
        <div v-else-if="art.chart" class="art-ops">
          <div v-if="!art.showData" class="chart-modes" role="group" aria-label="切换图表形态">
            <button v-for="m in art.modes" :key="m.value" type="button" class="mode-btn"
              :class="{ active: art.mode === m.value }" :aria-pressed="art.mode === m.value"
              @click="chartModes[art.id] = m.value">{{ m.label }}</button>
          </div>
          <button type="button" class="op-btn" @click="tableModes[art.id] = !art.showData">
            {{ art.showData ? '返回图表' : '查看数据' }}
          </button>
          <template v-if="!art.showData">
            <button v-if="!preview && x?.previewArtifact" type="button" class="op-btn" title="在右侧分屏预览" @click="x.previewArtifact(art)">
              <el-icon><Monitor /></el-icon>分屏
            </button>
            <button type="button" class="op-btn" title="保存高清 PNG 图表" aria-label="保存高清 PNG 图表" @click="exportPng(art)">
              <el-icon><Download /></el-icon>PNG
            </button>
            <button type="button" class="op-btn" title="全屏放大查看" aria-label="全屏放大查看" @click="zoomedId = art.id">
              <el-icon><FullScreen /></el-icon>
            </button>
          </template>
        </div>
        <div v-else-if="!preview && x?.previewArtifact" class="art-ops">
          <button type="button" class="op-btn" title="在右侧分屏查看报表" @click="x.previewArtifact(art)">
            <el-icon><Monitor /></el-icon>分屏预览
          </button>
        </div>
      </header>

      <div v-if="art.isHtml" class="art-html-body" :class="{ compact, preview }">
        <iframe
          class="html-frame"
          sandbox="allow-scripts"
          referrerpolicy="no-referrer"
          :srcdoc="art.html || ''"
          :title="art.title || 'HTML 交互简报'"
        />
      </div>
      <div v-else-if="!art.showData" class="art-chart-body">
        <p v-if="art.pieFallback" class="data-note">这些数据不适合计算占比，已切换为柱状对比。</p>
        <Chart :ref="el => setChartRef(art.id, el)" :option="art.option" :height="compact ? '230px' : '290px'" />
      </div>
      <template v-else>
        <div v-if="art.kpis?.length" class="kpi-strip">
          <div v-for="(k, i) in art.kpis" :key="i" class="kpi-tile" :class="'tone-' + (k.tone || 'default')">
            <span class="kpi-lbl">{{ k.label }}</span>
            <strong class="kpi-val jc-num" :class="{ 'kpi-long': String(k.value).length > 14 }" >{{ k.value }}</strong>
          </div>
        </div>
        <div class="table-actions art-ops">
          <span class="count" role="status">{{ art.filtering ? '匹配 ' + art.matches.length + ' / ' + art.rows.length + ' 条' : '共 ' + art.rows.length + ' 条' }}</span>
          <input v-if="art.rows.length > 6" v-model="tableFilters[art.id]" class="tbl-filter" placeholder="筛选关键词…" type="search" aria-label="筛选报表行" />
          <button type="button" class="op-btn" title="复制为表格数据" :disabled="!art.matches.length" @click="copyTable(art)">
            <el-icon><CopyDocument /></el-icon>复制
          </button>
          <button type="button" class="op-btn primary" title="导出 CSV 表格（Excel 直接打开）" :disabled="!art.matches.length" @click="exportCsv(art)">
            <el-icon><Download /></el-icon>导出 CSV
          </button>
        </div>
        <p v-if="art.filtering" class="data-note">复制和导出 CSV 仅包含匹配行{{ art.kpis?.length ? '，上方指标仍为原报表口径' : '' }}。</p>
        <div class="art-tbl-wrap" tabindex="0" role="region" :aria-label="art.title + ' 报表数据'">
          <table class="art-tbl">
            <thead>
              <tr>
                <th scope="col" class="idx-col">#</th>
                <th v-for="(col, ci) in art.header" :key="ci" scope="col" :style="{ textAlign: art.align[ci] }"
                  :aria-sort="art.sort?.index === ci ? art.sort.dir === 1 ? 'ascending' : 'descending' : 'none'">
                  <button type="button" :title="'按' + col + '排序'" @click="sortBy(art, ci)">
                    {{ col }}<span aria-hidden="true">{{ art.sort?.index === ci ? art.sort.dir === 1 ? '↑' : '↓' : '↕' }}</span>
                  </button>
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in art.visible" :key="row.number">
                <td class="idx-col jc-num">{{ row.number }}</td>
                <td v-for="(value, ci) in row.values" :key="ci"
                  :style="{ textAlign: art.align[ci] }" :class="{ 'jc-num': typeof value === 'number' }">
                  {{ formatCell(value) }}
                </td>
              </tr>
              <tr v-if="!art.matches.length">
                <td :colspan="art.header.length + 1" class="tbl-empty">{{ art.filtering ? '没有符合筛选条件的记录' : '暂无明细' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="art.matches.length > 12" class="tbl-more">
          <button type="button" :aria-expanded="!!tableExpanded[art.id]" @click="tableExpanded[art.id] = !tableExpanded[art.id]">
            {{ tableExpanded[art.id] ? '收起明细' : '展开全部 ' + art.matches.length + ' 条记录' }}
          </button>
        </div>
      </template>
    </section>

    <el-dialog v-model="zoomVisible" :title="zoomedChart?.title || '图表详情'" width="min(960px, calc(100vw - 24px))" align-center append-to-body>
      <div v-if="zoomedChart" class="zoom-wrap">
        <div class="zoom-sub">
          <span v-if="zoomedChart.subtitle">{{ zoomedChart.subtitle }}</span>
          <span v-if="zoomedChart.unit">单位：{{ zoomedChart.unit }}</span>
          <span class="sp" />
          <el-button size="small" @click="exportPng(zoomedChart, zoomChart)">下载高清 PNG</el-button>
        </div>
        <Chart ref="zoomChart" :option="zoomedChart.option" height="min(460px, 60dvh)" />
      </div>
    </el-dialog>

    <el-dialog v-model="zoomHtmlVisible" :title="zoomedHtml?.title || 'HTML 交互简报'" width="min(1120px, calc(100vw - 24px))" align-center append-to-body>
      <div v-if="zoomedHtml" class="zoom-wrap">
        <div class="zoom-sub">
          <span v-if="zoomedHtml.subtitle">{{ zoomedHtml.subtitle }}</span>
          <span class="sp" />
          <el-button size="small" :icon="Printer" @click="printHtml(zoomedHtml)">打印 / 导出 PDF</el-button>
          <el-button size="small" type="primary" :icon="Download" @click="exportHtml(zoomedHtml)">下载 .html 源码</el-button>
        </div>
        <iframe
          class="html-frame html-frame-full"
          sandbox="allow-scripts"
          referrerpolicy="no-referrer"
          :srcdoc="zoomedHtml.html || ''"
          :title="zoomedHtml.title || 'HTML 交互简报'"
        />
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, inject, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { CopyDocument, Download, FullScreen, Monitor, Printer } from '@element-plus/icons-vue'
import Chart from '@/components/Chart.vue'
import { artifactTable, copyGrid, downloadHtmlFile, printHtmlDocument, spreadsheetCell } from '@/utils/richText'

const x = inject('xiaoju', null)

const props = defineProps({
  artifacts: { type: Array, default: () => [] },
  compact: Boolean,
  preview: Boolean,
})

const modes = [
  { value: 'bar', label: '柱状' },
  { value: 'line', label: '折线' },
  { value: 'horizontal_bar', label: '横条' },
]
const pieModes = [...modes, { value: 'pie', label: '环形' }]
const PALETTE = ['#1b3275', '#2f6b4f', '#b0894f', '#4a6382', '#9a5b4a', '#5d7f73', '#7d8aa6', '#c9b48a']
const chartModes = reactive({}), tableModes = reactive({})
const tableFilters = reactive({}), tableExpanded = reactive({}), sorts = reactive({})
const chartRefs = new Map()
const zoomedId = ref(''), zoomChart = ref()
const zoomedHtmlId = ref('')
const collator = new Intl.Collator('zh-CN', { numeric: true })
const formatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 20 })
const empty = v => v == null || v === ''
function formatCell(v) {
  if (empty(v)) return '—'
  if (typeof v !== 'number') return String(v)
  if (!Number.isFinite(v)) return '—'
  return v && Math.abs(v) < 1e-12 ? String(v) : formatter.format(v)
}
function formatted(v, unit) { return empty(v) || !Number.isFinite(Number(v)) ? '—' : formatCell(Number(v)) + unit }

function sortBy(art, index) {
  const old = art.sort
  sorts[art.id] = old?.index !== index ? { index, dir: 1 } : old.dir === 1 ? { index, dir: -1 } : null
}

function compare(a, b, sort) {
  const x = a.values[sort.index], y = b.values[sort.index]
  if (empty(x) || empty(y)) return Number(empty(x)) - Number(empty(y))
  return sort.dir * (typeof x === 'number' && typeof y === 'number' ? x - y : collator.compare(String(x), String(y)))
}

// 筛选、排序其他数据表时保留图例的选择，不重复初始化图表。
const chartOptions = computed(() => new Map(props.artifacts.filter(art => art.type === 'chart').map(art => {
  const values = art.series?.[0]?.data || []
  const canPie = art.series?.length === 1 && values.length === art.categories?.length &&
    values.every(v => Number.isFinite(v) && v >= 0) && values.some(v => v > 0)
  const pieFallback = art.chartType === 'pie' && !canPie
  const selected = chartModes[art.id]
  const mode = selected && (selected !== 'pie' || canPie) ? selected : pieFallback ? 'bar' : art.chartType || 'bar'
  return [art.id, { pieFallback, mode, modes: canPie ? pieModes : modes, option: buildChartOption(art, mode) }]
})))

const items = computed(() => props.artifacts.map(art => {
  const id = art.id, isHtml = art.type === 'html', chart = art.type === 'chart'
  if (isHtml) return { ...art, isHtml: true, chart: false, showData: false }
  const showData = !chart || !!tableModes[id]
  if (!showData) return { ...art, isHtml: false, chart, showData, ...chartOptions.value.get(id) }
  const { header, rows } = artifactTable(art)
  const kw = (tableFilters[id] || '').trim().toLowerCase()
  const sort = sorts[id]
  const matches = rows.map((values, i) => ({ values, number: i + 1 }))
    .filter(r => !kw || r.values.some(v => String(v).toLowerCase().includes(kw) || formatCell(v).toLowerCase().includes(kw)))
  if (sort) matches.sort((a, b) => compare(a, b, sort))
  const align = header.map((_, ci) => {
    const typed = rows.filter(r => !empty(r[ci]))
    return typed.length && typed.every(r => typeof r[ci] === 'number') ? 'right' : art.columns?.[ci]?.align || 'left'
  })
  return { ...art, isHtml: false, chart, showData, rows, header, align, filtering: !!kw, sort, matches, visible: tableExpanded[id] ? matches : matches.slice(0, 12) }
}))

const zoomedChart = computed(() => items.value.find(a => a.id === zoomedId.value))
const zoomVisible = computed({
  get: () => Boolean(zoomedChart.value),
  set: v => { if (!v) zoomedId.value = '' },
})
const zoomedHtml = computed(() => items.value.find(a => a.isHtml && a.id === zoomedHtmlId.value))
const zoomHtmlVisible = computed({
  get: () => Boolean(zoomedHtml.value),
  set: v => { if (!v) zoomedHtmlId.value = '' },
})
function printHtml(art) {
  printHtmlDocument(art.title || 'HTML 交互简报', art.html || '')
}
function exportHtml(art) {
  downloadHtmlFile(art.title || 'HTML 交互简报', art.html || '')
}
function setChartRef(id, el) {
  if (el) chartRefs.set(id, el)
  else chartRefs.delete(id)
}

function buildChartOption(art, chartType) {
  const categories = art.categories || []
  const series = art.series || []
  const unit = art.unit || ''
  const common = {
    animation: false, color: PALETTE, aria: { enabled: true, description: art.title + '。点击查看数据可逐行核对。' },
  }
  const legend = { type: 'scroll', left: 6, right: 6, textStyle: { color: '#4a4d55', fontSize: 12, width: 126, overflow: 'truncate' } }
  if (chartType === 'pie') {
    const first = series[0]?.data || []
    return {
      ...common,
      tooltip: {
        renderMode: 'richText', confine: true, trigger: 'item',
        formatter: p => [p.name, formatted(p.value, unit) + '（' + p.percent + '%）'].join('\n'),
      },
      legend: { ...legend, bottom: 0 },
      series: [{
        name: series[0]?.name || art.title, type: 'pie', radius: ['42%', '69%'], center: ['50%', '44%'],
        stillShowZeroSum: false, itemStyle: { borderRadius: 5, borderColor: '#fff', borderWidth: 2 },
        label: { color: '#354665', fontSize: 11, formatter: '{d}%', show: categories.length <= 8 },
        data: categories.map((name, idx) => ({ name, value: first[idx] })),
      }],
    }
  }
  const horizontal = chartType === 'horizontal_bar'
  const line = chartType === 'line'
  const categoryAxis = {
    type: 'category', data: categories, inverse: horizontal,
    axisLabel: { color: '#4a4d55', fontSize: 11, hideOverlap: true, width: horizontal ? 92 : 72, overflow: 'truncate' },
    axisLine: { lineStyle: { color: '#e6e2d9' } },
  }
  const valueAxis = {
    type: 'value', splitNumber: 4,
    axisLabel: { color: '#656e7e', fontSize: 11, hideOverlap: true, formatter: v => formatCell(v) },
    splitLine: { lineStyle: { color: '#eceff5' } },
  }
  return {
    ...common,
    tooltip: {
      renderMode: 'richText', confine: true, trigger: 'axis',
      axisPointer: { type: line ? 'line' : 'shadow' },
      valueFormatter: val => formatted(val, unit),
    },
    legend: series.length > 1 ? { ...legend, top: 0 } : undefined,
    grid: { top: series.length > 1 ? 42 : 18, left: 6, right: 26, bottom: 8, containLabel: true },
    xAxis: horizontal ? valueAxis : categoryAxis,
    yAxis: horizontal ? categoryAxis : valueAxis,
    series: series.map(s => ({
      name: s.name, type: line ? 'line' : 'bar', smooth: false,
      barMaxWidth: 34, symbolSize: line ? 6 : undefined,
      itemStyle: line ? undefined : { borderRadius: horizontal ? [0, 4, 4, 0] : [4, 4, 0, 0] },
      data: (s.data || []).map(v => empty(v) ? null : Number(v)),
    })),
  }
}

function download(art, ext, url) {
  const a = document.createElement('a')
  a.href = url
  a.download = (art.title || '小聚报表').replace(/[\\/:*?"<>|]/g, '_') + '.' + ext
  a.click()
}

async function exportPng(art, chart = chartRefs.get(art.id)) {
  try {
    const instance = chart?.getInstance?.()
    const src = instance.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: '#ffffff', excludeComponents: ['tooltip'] })
    const image = new Image()
    image.src = src
    await image.decode()
    const canvas = document.createElement('canvas')
    canvas.width = image.naturalWidth
    canvas.height = image.naturalHeight + 116
    const ctx = canvas.getContext('2d')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.fillStyle = '#1b3275'
    ctx.font = '600 32px system-ui'
    ctx.fillText(art.title, 24, 46, canvas.width - 48)
    ctx.fillStyle = '#4a4d55'
    ctx.font = '24px system-ui'
    ctx.fillText([art.unit && '单位：' + art.unit, art.subtitle].filter(Boolean).join(' · '), 24, 88, canvas.width - 48)
    ctx.drawImage(image, 0, 116)
    download(art, 'png', canvas.toDataURL())
  } catch { ElMessage.warning('图片导出失败，请重试') }
}
function selectedGrid(art) {
  return [art.header, ...art.matches.map(r => r.values)]
}
function exportCsv(art) {
  const esc = v => '"' + spreadsheetCell(v).replace(/"/g, '""') + '"'
  const content = selectedGrid(art).map(row => row.map(esc).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob(['\uFEFF' + content], { type: 'text/csv;charset=utf-8' }))
  download(art, 'csv', url)
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}
async function copyTable(art) {
  try {
    await navigator.clipboard.writeText(copyGrid(selectedGrid(art)))
    ElMessage.success('已复制 ' + art.matches.length + ' 条记录，可粘贴至 Excel')
  } catch { ElMessage.warning('复制失败，请使用导出 CSV') }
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
  container-type: inline-size;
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
.art-badge.html { background: #e8f0fe; color: #1b3275; border: 1px solid #cddaf4; }
.art-meta.clickable { cursor: pointer; }
.art-meta.clickable:hover h4 { color: var(--jc-brand); }
.art-html-body { background: #fff; }
.html-frame {
  display: block;
  width: 100%;
  height: 360px;
  border: 0;
  background: #fff;
}
.art-html-body.compact .html-frame { height: 240px; }
.art-html-body.preview .html-frame { height: 520px; }
.html-frame-full { height: min(74dvh, 720px); border: 1px solid var(--jc-line); border-radius: 8px; }
.art-titles { min-width: 0; overflow-wrap: anywhere; }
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
  min-width: 0;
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
.art-chart-body { padding: 12px 10px 10px; }

.kpi-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 10px;
  padding: 12px 15px;
  background: var(--jc-surface-2);
  border-bottom: 1px solid var(--jc-line-2);
}
.kpi-tile {
  min-width: 0;
  overflow-wrap: anywhere;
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
  overflow: auto;
  max-height: min(60dvh, 560px);
  scrollbar-width: thin;
}
.art-tbl {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 13px;
}
.art-tbl th, .art-tbl td {
  padding: 9px 12px;
  border-bottom: 1px solid var(--jc-line-2);
  white-space: nowrap;
}
.art-tbl th {
  position: sticky; top: 0; z-index: 1;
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
  flex-wrap: wrap; overflow-wrap: anywhere;
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
  color: var(--jc-ink-3);
  font-size: 12.5px;
}
.zoom-sub .sp { flex: 1; }

.art-tbl th button { font: inherit; cursor: pointer; color: inherit; padding: 0; border: none; background: transparent; }
.art-tbl th button span { margin-left: 5px; color: #71819e; }
.art-tbl th[aria-sort]:not([aria-sort="none"]) button { color: var(--jc-brand); }
.art-tbl td:not(.jc-num) { min-width: 74px; max-width: 360px; white-space: pre-wrap; overflow-wrap: anywhere; }
.table-actions { padding: 10px 14px; }
.count,.data-note { color: var(--jc-ink-3); font-size: 12px; line-height: 1.6; }
.count { margin-right: auto; }
.data-note { margin: 0 0 8px; padding: 0 14px; }
.op-btn:disabled { opacity: .52; cursor: default; }

@container (max-width: 396px) {
  .table-actions { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; padding-inline: 8px; }
  .table-actions .count { grid-column: 1 / -1; }
  .table-actions .tbl-filter { width: 100%; min-width: 0; }
  .table-actions .op-btn { justify-content: center; padding-inline: 6px; }
  .kpi-tile:has(.kpi-long) { grid-column: 1 / -1; }
}
@container (max-width: 520px) {
  .art-meta { flex-basis: 100%; }
  .art-hd { padding: 12px; }
  .art-ops { flex-wrap: wrap; }
  .op-btn,.tbl-filter,.mode-btn { min-height: 32px; }
  .kpi-tile { padding: 8px; }
  .kpi-val { font-size: 15px; }
  .art-chart-body { padding-inline: 4px; }
  .art-tbl th,.art-tbl td { padding-inline: 8px; }
  .art-tbl td:not(.jc-num) { max-width: 210px; }
  .art-titles small { overflow-wrap: anywhere; }
  .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
