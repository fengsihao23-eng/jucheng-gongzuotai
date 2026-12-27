<!-- U13 · LLM Wiki 知识图谱与健康体检面板：调用 GET /kb-wiki/graph 与 POST /kb-wiki/lint -->
<template>
  <el-dialog
    v-model="visible"
    title="知识图谱 Wiki 与健康体检"
    width="min(1080px, calc(100vw - 24px))"
    align-center
    append-to-body
    class="wiki-graph-dlg"
    @open="onOpen"
  >
    <!-- 顶部统计 KPI 条 -->
    <div class="wg-stats">
      <div class="wg-stat">
        <span>知识词条</span>
        <strong class="jc-num">{{ stats.nodeCount }}</strong>
      </div>
      <div class="wg-stat">
        <span>双向链接</span>
        <strong class="jc-num">{{ stats.edgeCount }}</strong>
      </div>
      <div class="wg-stat" :class="{ warn: stats.orphanCount > 0 }">
        <span>孤岛文档</span>
        <strong class="jc-num">{{ stats.orphanCount }}</strong>
      </div>
      <div class="wg-stat" :class="healthTone">
        <span>Wiki 健康分</span>
        <strong class="jc-num">{{ lintReport ? lintReport.score + ' 分' : '未体检' }}</strong>
      </div>
      <div class="wg-stat-ops">
        <el-button size="small" :icon="Refresh" :loading="loadingGraph" @click="loadGraph">刷新图谱</el-button>
        <el-button size="small" type="primary" :icon="DocumentChecked" :loading="linting" @click="runLint(true)">
          一键健康体检
        </el-button>
      </div>
    </div>

    <el-alert
      v-if="serviceNotice"
      type="info"
      :closable="false"
      show-icon
      class="mb-12"
      :title="serviceNotice"
    />

    <el-tabs v-model="activeTab" class="wg-tabs">
      <!-- Tab 1: 知识图谱与双链可视化 -->
      <el-tab-pane label="知识图谱浏览" name="graph">
        <div v-loading="loadingGraph" class="wg-split">
          <!-- 左栏：可搜索节点列表 -->
          <div class="wg-list-col">
            <div class="wg-filters">
              <el-input v-model="search" size="small" clearable placeholder="搜索词条标题 / 分类 / 标签" :prefix-icon="Search" />
              <div class="wg-filter-pills">
                <button type="button" :class="{ on: nodeFilter === 'all' }" @click="nodeFilter = 'all'">全部 {{ nodes.length }}</button>
                <button type="button" :class="{ on: nodeFilter === 'linked' }" @click="nodeFilter = 'linked'">有关联 {{ linkedCount }}</button>
                <button type="button" :class="{ on: nodeFilter === 'orphan' }" @click="nodeFilter = 'orphan'">孤岛 {{ stats.orphanCount }}</button>
              </div>
            </div>

            <div class="wg-nodes" role="listbox" aria-label="知识词条节点">
              <button
                v-for="node in filteredNodes"
                :key="node.id"
                type="button"
                class="wg-node-row"
                :class="{ active: selectedId === node.id, orphan: node.isOrphan }"
                @click="selectNode(node.id)"
              >
                <i class="dot" :style="{ background: categoryColor(node.category) }" />
                <div class="nr-main">
                  <b class="jc-ellipsis">{{ node.title }}</b>
                  <small>{{ node.category || '未分类' }}<template v-if="node.department"> · {{ node.department }}</template></small>
                </div>
                <span class="nr-deg jc-num" :title="`入链 ${node.inCount} · 出链 ${node.outCount}`">
                  {{ node.isOrphan ? '孤岛' : `←${node.inCount} →${node.outCount}` }}
                </span>
              </button>
              <p v-if="!filteredNodes.length && !loadingGraph" class="wg-empty">
                {{ nodes.length ? '没有匹配的词条节点' : '当前权限范围内暂无图谱词条，可先将对话成果「沉淀至 Wiki」。' }}
              </p>
            </div>
          </div>

          <!-- 右栏：轻量纯 SVG 关系可视化 + 节点详情 -->
          <div class="wg-canvas-col">
            <div class="canvas-hd">
              <span v-if="selectedNode">
                双链上下游关系 · <b>{{ selectedNode.title }}</b>
              </span>
              <span v-else>知识图谱全景（点击任意节点查看上下游双链）</span>
              <div class="canvas-ops">
                <button v-if="selectedNode" type="button" class="link-btn" @click="selectedId = ''">返回全景</button>
              </div>
            </div>

            <!-- 焦点节点的上下游三栏贝塞尔关系图 -->
            <div v-if="selectedNode" class="svg-stage">
              <svg viewBox="0 0 640 310" class="rel-svg" role="img" :aria-label="`${selectedNode.title} 双链上下游关系图`">
                <!-- 上游连线 -->
                <path
                  v-for="item in upstreamLayout"
                  :key="'in-' + item.node.id"
                  :d="`M 164 ${item.y} C 218 ${item.y}, 214 155, 250 155`"
                  class="edge-in"
                />
                <!-- 下游连线 -->
                <path
                  v-for="item in downstreamLayout"
                  :key="'out-' + item.node.id"
                  :d="`M 390 155 C 426 155, 422 ${item.y}, 476 ${item.y}`"
                  class="edge-out"
                />
                <!-- 上游节点 -->
                <g
                  v-for="item in upstreamLayout"
                  :key="'un-' + item.node.id"
                  class="svg-node"
                  @click="selectNode(item.node.id)"
                >
                  <rect x="14" :y="item.y - 16" width="150" height="32" rx="8" class="node-box side" />
                  <circle cx="27" :cy="item.y" r="4" :fill="categoryColor(item.node.category)" />
                  <text x="37" :y="item.y + 4" class="node-txt">{{ truncate(item.node.title, 10) }}</text>
                </g>
                <!-- 中央焦点节点 -->
                <g class="svg-node center">
                  <rect x="250" y="126" width="140" height="58" rx="12" class="node-box focus" />
                  <text x="320" y="151" text-anchor="middle" class="focus-title">{{ truncate(selectedNode.title, 10) }}</text>
                  <text x="320" y="170" text-anchor="middle" class="focus-sub">
                    入链 {{ upstreamNodes.length }} · 出链 {{ downstreamNodes.length }}
                  </text>
                </g>
                <!-- 下游节点 -->
                <g
                  v-for="item in downstreamLayout"
                  :key="'dn-' + item.node.id"
                  class="svg-node"
                  @click="selectNode(item.node.id)"
                >
                  <rect x="476" :y="item.y - 16" width="150" height="32" rx="8" class="node-box side" />
                  <circle cx="489" :cy="item.y" r="4" :fill="categoryColor(item.node.category)" />
                  <text x="499" :y="item.y + 4" class="node-txt">{{ truncate(item.node.title, 10) }}</text>
                </g>
                <!-- 两侧列标题 -->
                <text x="89" y="20" text-anchor="middle" class="col-cap">上游引用（{{ upstreamNodes.length }}）</text>
                <text x="320" y="20" text-anchor="middle" class="col-cap">当前词条</text>
                <text x="551" y="20" text-anchor="middle" class="col-cap">下游链接（{{ downstreamNodes.length }}）</text>
                <text v-if="!upstreamNodes.length" x="89" y="158" text-anchor="middle" class="empty-cap">暂无上游引用</text>
                <text v-if="!downstreamNodes.length" x="551" y="158" text-anchor="middle" class="empty-cap">暂无下游链接</text>
              </svg>
            </div>

            <!-- 全景图谱环形拓扑视图（纯 SVG，最多渲染核心 Top 32 节点） -->
            <div v-else class="svg-stage">
              <svg v-if="overviewNodes.length" viewBox="0 0 640 310" class="rel-svg" role="img" aria-label="知识图谱全景拓扑">
                <line
                  v-for="(edge, idx) in overviewEdges"
                  :key="'ov-e-' + idx"
                  :x1="edge.x1"
                  :y1="edge.y1"
                  :x2="edge.x2"
                  :y2="edge.y2"
                  class="ov-edge"
                />
                <g
                  v-for="pt in overviewNodes"
                  :key="'ov-n-' + pt.node.id"
                  class="svg-node"
                  @click="selectNode(pt.node.id)"
                >
                  <circle :cx="pt.x" :cy="pt.y" :r="pt.r" :fill="categoryColor(pt.node.category)" class="ov-circle" />
                  <text :x="pt.x" :y="pt.y + pt.r + 12" text-anchor="middle" class="ov-lbl">{{ truncate(pt.node.title, 7) }}</text>
                </g>
              </svg>
              <div v-else class="wg-empty-stage">暂无可视化的知识图谱节点</div>
            </div>

            <!-- 节点详情底栏 -->
            <div v-if="selectedNode" class="node-detail">
              <div class="nd-top">
                <div>
                  <h4>{{ selectedNode.title }}</h4>
                  <div class="nd-meta">
                    <StatusPill v-if="selectedNode.category" :text="selectedNode.category" tone="brand" />
                    <StatusPill v-if="selectedNode.isOrphan" text="孤岛文档" tone="warn" />
                    <span v-if="selectedNode.department" class="jc-muted jc-small">{{ selectedNode.department }}</span>
                    <span v-if="selectedNode.updatedAt" class="jc-muted jc-small">更新于 {{ formatDate(selectedNode.updatedAt) }}</span>
                  </div>
                </div>
                <div class="nd-actions">
                  <el-button v-if="selectedNode.docId" size="small" @click="openInKb(selectedNode.docId)">查看原文档</el-button>
                  <el-button size="small" type="primary" plain @click="askAboutNode(selectedNode)">让小聚解读</el-button>
                </div>
              </div>
              <p v-if="selectedNode.summary" class="nd-summary">{{ selectedNode.summary }}</p>
              <div v-if="selectedNode.tags?.length" class="nd-tags">
                <span v-for="t in selectedNode.tags" :key="t" class="tag">#{{ t }}</span>
              </div>
            </div>
          </div>
        </div>
      </el-tab-pane>

      <!-- Tab 2: Wiki 健康体检 -->
      <el-tab-pane label="Wiki 健康体检" name="lint">
        <div v-loading="linting" class="lint-wrap">
          <div v-if="!lintReport && !linting" class="lint-cta">
            <div class="lint-cta-icon"><el-icon :size="32"><DocumentChecked /></el-icon></div>
            <h4>扫描知识库双链结构与时效性</h4>
            <p>自动识别孤岛文档、悬空断链 [[不存在词条]]、长期未更新的陈旧内容，并给出可执行维护建议。</p>
            <el-button type="primary" @click="runLint(false)">开始 Wiki 健康体检</el-button>
          </div>

          <template v-else-if="lintReport">
            <div class="lint-hero">
              <!-- SVG 环形健康分 -->
              <div class="score-ring" :class="healthTone">
                <svg viewBox="0 0 96 96" width="88" height="88" aria-hidden="true">
                  <circle cx="48" cy="48" r="40" fill="none" stroke="var(--jc-line-2)" stroke-width="7" />
                  <circle
                    cx="48"
                    cy="48"
                    r="40"
                    fill="none"
                    stroke="currentColor"
                    stroke-width="7"
                    stroke-linecap="round"
                    :stroke-dasharray="251.2"
                    :stroke-dashoffset="251.2 * (1 - Math.max(0, Math.min(100, lintReport.score)) / 100)"
                    transform="rotate(-90 48 48)"
                  />
                </svg>
                <div class="score-val jc-num">
                  <b>{{ lintReport.score }}</b>
                  <small>健康分</small>
                </div>
              </div>
              <div class="lint-summary">
                <div class="lint-sum-hd">
                  <h4>{{ healthHeading }}</h4>
                  <StatusPill :text="healthGrade" :tone="healthTone" />
                </div>
                <p>{{ lintReport.summary || '已完成当前权限范围内知识词条的关联完整度与时效扫描。' }}</p>
                <div class="lint-pills">
                  <span>孤岛文档：<b>{{ lintReport.orphans.length }}</b> 篇</span>
                  <span>悬空断链：<b>{{ lintReport.brokenLinks.length }}</b> 处</span>
                  <span>陈旧文档：<b>{{ lintReport.staleDocs.length }}</b> 篇</span>
                </div>
              </div>
            </div>

            <div class="lint-grid">
              <!-- 孤岛文档 -->
              <section class="lint-box">
                <header>
                  <b>孤岛文档</b>
                  <StatusPill :text="`${lintReport.orphans.length} 篇`" :tone="lintReport.orphans.length ? 'warn' : 'up'" />
                </header>
                <ul v-if="lintReport.orphans.length" class="issue-list">
                  <li v-for="(item, i) in lintReport.orphans" :key="'or-' + i">
                    <span class="il-title">{{ item.title }}</span>
                    <small v-if="item.category">{{ item.category }}</small>
                    <button v-if="item.docId" type="button" class="il-act" @click="openInKb(item.docId)">查看</button>
                  </li>
                </ul>
                <p v-else class="ok-note">未发现孤岛文档，词条网络连通良好。</p>
              </section>

              <!-- 悬空断链 -->
              <section class="lint-box">
                <header>
                  <b>悬空断链</b>
                  <StatusPill :text="`${lintReport.brokenLinks.length} 处`" :tone="lintReport.brokenLinks.length ? 'down' : 'up'" />
                </header>
                <ul v-if="lintReport.brokenLinks.length" class="issue-list">
                  <li v-for="(item, i) in lintReport.brokenLinks" :key="'br-' + i">
                    <div class="il-stack">
                      <span class="il-title">[[{{ item.target }}]]</span>
                      <small v-if="item.source">引用自：{{ item.source }}</small>
                    </div>
                    <button type="button" class="il-act" @click="askFillBroken(item)">补齐草稿</button>
                  </li>
                </ul>
                <p v-else class="ok-note">所有双向链接均有目标词条对应。</p>
              </section>

              <!-- 陈旧文档 -->
              <section class="lint-box">
                <header>
                  <b>陈旧文档</b>
                  <StatusPill :text="`${lintReport.staleDocs.length} 篇`" :tone="lintReport.staleDocs.length ? 'warn' : 'up'" />
                </header>
                <ul v-if="lintReport.staleDocs.length" class="issue-list">
                  <li v-for="(item, i) in lintReport.staleDocs" :key="'st-' + i">
                    <span class="il-title">{{ item.title }}</span>
                    <small>{{ item.days ? `${item.days} 天未更新` : formatDate(item.updatedAt) }}</small>
                    <button v-if="item.docId" type="button" class="il-act" @click="openInKb(item.docId)">核对</button>
                  </li>
                </ul>
                <p v-else class="ok-note">词条时效性良好，暂无过期陈旧文档。</p>
              </section>

              <!-- 改进建议 -->
              <section class="lint-box">
                <header>
                  <b>改进建议</b>
                  <StatusPill :text="`${lintReport.suggestions.length} 条`" tone="brand" />
                </header>
                <ul v-if="lintReport.suggestions.length" class="suggest-list">
                  <li v-for="(tip, i) in lintReport.suggestions" :key="'sg-' + i">{{ tip }}</li>
                </ul>
                <p v-else class="ok-note">知识图谱结构健康，保持定期沉淀即可。</p>
              </section>
            </div>
          </template>
        </div>
      </el-tab-pane>
    </el-tabs>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { DocumentChecked, Refresh, Search } from '@element-plus/icons-vue'
import api from '@/api/client'
import { date as formatDate } from '@/utils/format'

const props = defineProps({
  modelValue: Boolean,
})
const emit = defineEmits(['update:modelValue', 'open-doc', 'ask-xiaoju'])

const router = useRouter()
const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const PALETTE = ['#1b3275', '#2f6b4f', '#b0894f', '#4a6382', '#9a5b4a', '#5d7f73', '#7d8aa6']
const activeTab = ref('graph')
const loadingGraph = ref(false)
const linting = ref(false)
const serviceNotice = ref('')
const search = ref('')
const nodeFilter = ref('all')
const selectedId = ref('')
const rawNodes = ref([])
const rawEdges = ref([])
const apiStats = ref(null)
const lintReport = ref(null)

function categoryColor(cat) {
  const s = String(cat || 'default')
  let hash = 0
  for (let i = 0; i < s.length; i++) hash = (hash * 31 + s.charCodeAt(i)) >>> 0
  return PALETTE[hash % PALETTE.length]
}

const truncate = (text, max) => {
  const s = String(text || '')
  return s.length > max ? s.slice(0, max) + '…' : s
}

const normalizedEdges = computed(() => rawEdges.value
  .map((e) => ({
    source: String(e.source ?? e.from ?? e.from_id ?? ''),
    target: String(e.target ?? e.to ?? e.to_id ?? ''),
    label: e.label || e.type || '',
  }))
  .filter(e => e.source && e.target && e.source !== e.target))

const nodes = computed(() => {
  const inMap = new Map()
  const outMap = new Map()
  for (const e of normalizedEdges.value) {
    outMap.set(e.source, (outMap.get(e.source) || 0) + 1)
    inMap.set(e.target, (inMap.get(e.target) || 0) + 1)
  }
  return rawNodes.value.map((n, idx) => {
    const id = String(n.id ?? n.doc_id ?? n.slug ?? `n-${idx}`)
    const inCount = Number(n.in_degree ?? n.inbound_count ?? inMap.get(id) ?? 0)
    const outCount = Number(n.out_degree ?? n.outbound_count ?? outMap.get(id) ?? 0)
    const isOrphan = typeof n.is_orphan === 'boolean' ? n.is_orphan : (inCount + outCount === 0)
    return {
      id,
      docId: n.doc_id ?? (typeof n.id === 'number' ? n.id : null),
      title: n.title || n.label || n.name || `词条 #${idx + 1}`,
      category: n.category || '',
      department: n.department_name || n.department || '',
      summary: n.summary || n.description || '',
      tags: Array.isArray(n.tags) ? n.tags : [],
      updatedAt: n.updated_at || n.updatedAt || '',
      inCount,
      outCount,
      degree: inCount + outCount,
      isOrphan,
    }
  })
})

const nodeById = computed(() => new Map(nodes.value.map(n => [n.id, n])))
const linkedCount = computed(() => nodes.value.filter(n => !n.isOrphan).length)

const stats = computed(() => ({
  nodeCount: apiStats.value?.total_docs ?? apiStats.value?.total_nodes ?? apiStats.value?.nodes ?? apiStats.value?.doc_count ?? nodes.value.length,
  edgeCount: apiStats.value?.resolved_links ?? apiStats.value?.total_edges ?? apiStats.value?.edges ?? apiStats.value?.link_count ?? normalizedEdges.value.length,
  orphanCount: apiStats.value?.orphan_count ?? apiStats.value?.orphans ?? nodes.value.filter(n => n.isOrphan).length,
}))

const filteredNodes = computed(() => {
  const kw = search.value.trim().toLowerCase()
  return nodes.value
    .filter((n) => {
      if (nodeFilter.value === 'orphan' && !n.isOrphan) return false
      if (nodeFilter.value === 'linked' && n.isOrphan) return false
      if (!kw) return true
      return [n.title, n.category, n.department, ...(n.tags || [])].some(v => String(v || '').toLowerCase().includes(kw))
    })
    .sort((a, b) => b.degree - a.degree)
})

const selectedNode = computed(() => nodeById.value.get(selectedId.value) || null)

const upstreamNodes = computed(() => {
  if (!selectedNode.value) return []
  const ids = [...new Set(normalizedEdges.value.filter(e => e.target === selectedNode.value.id).map(e => e.source))]
  return ids.map(id => nodeById.value.get(id)).filter(Boolean)
})

const downstreamNodes = computed(() => {
  if (!selectedNode.value) return []
  const ids = [...new Set(normalizedEdges.value.filter(e => e.source === selectedNode.value.id).map(e => e.target))]
  return ids.map(id => nodeById.value.get(id)).filter(Boolean)
})

function distributeY(list) {
  const sliced = list.slice(0, 6)
  if (!sliced.length) return []
  const top = 56, bottom = 274
  if (sliced.length === 1) return [{ node: sliced[0], y: 155 }]
  const step = (bottom - top) / (sliced.length - 1)
  return sliced.map((node, i) => ({ node, y: Math.round(top + i * step) }))
}
const upstreamLayout = computed(() => distributeY(upstreamNodes.value))
const downstreamLayout = computed(() => distributeY(downstreamNodes.value))

// 全景拓扑布局（核心枢纽放内圈、普通节点放外圈）
const overviewNodes = computed(() => {
  const top = [...nodes.value].sort((a, b) => b.degree - a.degree).slice(0, 28)
  if (!top.length) return []
  const cx = 320, cy = 155
  const innerCount = Math.min(6, top.length)
  return top.map((node, idx) => {
    if (top.length === 1) return { node, x: cx, y: cy, r: 14 }
    const isInner = idx < innerCount && node.degree > 0
    const ringIndex = isInner ? idx : idx - innerCount
    const ringTotal = isInner ? innerCount : Math.max(1, top.length - innerCount)
    const rx = isInner ? 105 : 235
    const ry = isInner ? 58 : 112
    const angle = (ringIndex / ringTotal) * Math.PI * 2 - Math.PI / 2
    return {
      node,
      x: Math.round(cx + Math.cos(angle) * rx),
      y: Math.round(cy + Math.sin(angle) * ry),
      r: Math.min(13, Math.max(6, 6 + node.degree)),
    }
  })
})

const overviewEdges = computed(() => {
  const pos = new Map(overviewNodes.value.map(p => [p.node.id, p]))
  const out = []
  for (const e of normalizedEdges.value) {
    const a = pos.get(e.source)
    const b = pos.get(e.target)
    if (a && b) out.push({ x1: a.x, y1: a.y, x2: b.x, y2: b.y })
  }
  return out.slice(0, 90)
})

const healthTone = computed(() => {
  if (!lintReport.value) return ''
  if (lintReport.value.score >= 85) return 'up'
  if (lintReport.value.score >= 60) return 'warn'
  return 'down'
})
const healthGrade = computed(() => {
  if (!lintReport.value) return '未体检'
  if (lintReport.value.score >= 85) return '健康优良'
  if (lintReport.value.score >= 60) return '需适度整理'
  return '建议尽快治理'
})
const healthHeading = computed(() => {
  if (!lintReport.value) return ''
  if (lintReport.value.score >= 85) return '知识图谱关联紧密，状态健康'
  if (lintReport.value.score >= 60) return '存在少量孤岛或陈旧词条，建议补充双向链接'
  return '知识网络存在较多断链或孤岛，建议集中梳理'
})

function selectNode(id) {
  selectedId.value = id
}

async function loadGraph() {
  loadingGraph.value = true
  serviceNotice.value = ''
  try {
    const res = await api.get('/kb-wiki/graph', null, { silent: true })
    rawNodes.value = Array.isArray(res?.nodes) ? res.nodes : []
    rawEdges.value = Array.isArray(res?.edges || res?.links) ? (res.edges || res.links) : []
    apiStats.value = res?.stats || res?.summary || null
    if (!selectedId.value && nodes.value.length) {
      const hub = [...nodes.value].sort((a, b) => b.degree - a.degree)[0]
      if (hub && hub.degree > 0) selectedId.value = hub.id
    }
  } catch {
    rawNodes.value = []
    rawEdges.value = []
    apiStats.value = null
    serviceNotice.value = '知识图谱 Wiki 服务暂未启用或尚未完成初始化，请稍后重试。'
  } finally {
    loadingGraph.value = false
  }
}

function formatLintSummary(rawSummary, orphansLen, brokenLen, staleLen, dupLen) {
  if (typeof rawSummary === 'string' && rawSummary.trim()) return rawSummary.trim()
  if (rawSummary && typeof rawSummary === 'object') {
    const total = Number(rawSummary.total_docs ?? 0)
    const parts = [`本次共扫描 ${total} 篇有权可见文档`]
    if (orphansLen) parts.push(`孤岛 ${orphansLen} 篇`)
    if (brokenLen) parts.push(`悬空断链 ${brokenLen} 处`)
    if (staleLen) parts.push(`陈旧 ${staleLen} 篇`)
    if (dupLen) parts.push(`疑似重名 ${dupLen} 组`)
    if (parts.length === 1) parts.push('各项结构指标均健康')
    return parts.join(' · ') + '。'
  }
  return '已完成当前权限范围内知识词条的关联完整度与时效扫描。'
}

function normalizeLintReport(res) {
  const orphansRaw = res?.orphans || res?.orphan_docs || []
  const brokenRaw = res?.broken_links || res?.dangling_links || []
  const staleRaw = res?.stale_docs || res?.outdated_docs || []
  const dupRaw = res?.duplicate_titles || []
  const suggestionsRaw = res?.suggestions || res?.recommendations || []
  const score = Number(res?.health_score ?? res?.score ?? 100)
  return {
    score: Number.isFinite(score) ? Math.round(score) : 100,
    summary: formatLintSummary(res?.summary, orphansRaw.length, brokenRaw.length, staleRaw.length, dupRaw.length),
    orphans: orphansRaw.map(x => typeof x === 'string'
      ? { title: x, category: '', docId: null }
      : { title: x.title || x.name || '未命名文档', category: x.category || '', docId: x.doc_id ?? x.id ?? null }),
    brokenLinks: brokenRaw.map(x => typeof x === 'string'
      ? { target: x, source: '' }
      : { target: x.target_title || x.target || x.missing || x.link || '', source: x.source_title || x.source || x.doc_title || '' }),
    staleDocs: staleRaw.map(x => typeof x === 'string'
      ? { title: x, days: null, updatedAt: '', docId: null }
      : { title: x.title || x.name || '未命名文档', days: x.days_since_update ?? x.days_stale ?? x.days ?? null, updatedAt: x.updated_at || '', docId: x.doc_id ?? x.id ?? null }),
    suggestions: suggestionsRaw.map(x => typeof x === 'string' ? x : (x.message || x.text || x.title || '')).filter(Boolean),
  }
}

async function runLint(switchToTab = false) {
  if (switchToTab) activeTab.value = 'lint'
  linting.value = true
  serviceNotice.value = ''
  try {
    const res = await api.post('/kb-wiki/lint', {}, { silent: true, timeout: 45000 })
    lintReport.value = normalizeLintReport(res)
  } catch (err) {
    lintReport.value = null
    serviceNotice.value = err?.message || 'Wiki 健康体检执行失败，请稍后重试。'
  } finally {
    linting.value = false
  }
}

function openInKb(docId) {
  visible.value = false
  emit('open-doc', docId)
  if (router.currentRoute.value.path !== '/kb') {
    router.push({ path: '/kb', query: { doc: String(docId) } })
  }
}

function askAboutNode(node) {
  visible.value = false
  emit('ask-xiaoju', `请结合知识库词条《${node.title}》及其上下游关联知识，帮我梳理核心要点与实操建议。`)
}

function askFillBroken(item) {
  visible.value = false
  emit('ask-xiaoju', `知识库中存在悬空断链 [[${item.target}]]${item.source ? `（被《${item.source}》引用）` : ''}，请帮我起草该词条的结构化 Wiki 初稿（只生成草稿，待我确认后再入库）。`)
}

function onOpen() {
  loadGraph()
}
</script>

<style scoped>
.mb-12 { margin-bottom: 12px; }
.wg-stats {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}
.wg-stat {
  min-width: 112px;
  padding: 9px 14px;
  border-radius: 10px;
  border: 1px solid var(--jc-line);
  background: var(--jc-surface-2);
}
.wg-stat span { display: block; font-size: 11.5px; color: var(--jc-ink-3); }
.wg-stat strong { display: block; margin-top: 2px; font-size: 18px; color: var(--jc-brand); }
.wg-stat.up strong { color: var(--jc-up); }
.wg-stat.warn strong { color: var(--jc-warn); }
.wg-stat.down strong { color: var(--jc-down); }
.wg-stat-ops { margin-left: auto; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }

.wg-split {
  display: grid;
  grid-template-columns: 300px minmax(0, 1fr);
  gap: 14px;
  min-height: 440px;
}
.wg-list-col {
  display: flex;
  flex-direction: column;
  gap: 10px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  padding: 10px;
  background: var(--jc-surface-2);
  max-height: 500px;
}
.wg-filter-pills {
  display: flex;
  gap: 4px;
  margin-top: 8px;
}
.wg-filter-pills button {
  flex: 1;
  padding: 4px 6px;
  border: 1px solid var(--jc-line);
  border-radius: 6px;
  background: var(--jc-surface);
  color: var(--jc-ink-2);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.wg-filter-pills button.on {
  border-color: var(--jc-brand);
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  font-weight: 500;
}
.wg-nodes {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.wg-node-row {
  display: flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 8px 9px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: var(--jc-surface);
  text-align: left;
  font: inherit;
  cursor: pointer;
}
.wg-node-row:hover { border-color: var(--jc-brand-100); }
.wg-node-row.active {
  border-color: var(--jc-brand);
  background: var(--jc-brand-50);
}
.wg-node-row .dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
.nr-main { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.nr-main b { font-size: 13px; color: var(--jc-ink); font-weight: 500; }
.nr-main small { font-size: 11px; color: var(--jc-ink-3); }
.nr-deg { flex-shrink: 0; font-size: 11px; color: var(--jc-ink-3); }
.wg-node-row.orphan .nr-deg { color: var(--jc-warn); }
.wg-empty { text-align: center; color: var(--jc-ink-3); font-size: 12.5px; padding: 30px 10px; line-height: 1.6; }

.wg-canvas-col {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface);
  overflow: hidden;
}
.canvas-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 9px 14px;
  border-bottom: 1px solid var(--jc-line-2);
  background: var(--jc-surface-2);
  font-size: 12.5px;
  color: var(--jc-ink-2);
}
.link-btn {
  border: 0;
  background: none;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.link-btn:hover { text-decoration: underline; }
.svg-stage {
  background: radial-gradient(circle at center, #ffffff 0%, #faf9f6 100%);
  min-height: 310px;
  display: flex;
  align-items: center;
  justify-content: center;
}
.rel-svg { width: 100%; height: 310px; display: block; }
.edge-in { fill: none; stroke: #8d9ac0; stroke-width: 1.6; stroke-dasharray: 4 3; }
.edge-out { fill: none; stroke: #1b3275; stroke-width: 1.6; opacity: .72; }
.ov-edge { stroke: #cfd6e6; stroke-width: 1.1; }
.svg-node { cursor: pointer; }
.node-box.side { fill: #ffffff; stroke: #d7dce8; stroke-width: 1.2; transition: stroke .15s; }
.svg-node:hover .node-box.side { stroke: #1b3275; fill: #f5f7fc; }
.node-box.focus { fill: #1b3275; }
.node-txt { font-size: 11.5px; fill: #253144; }
.focus-title { font-size: 12.5px; font-weight: 600; fill: #ffffff; }
.focus-sub { font-size: 10.5px; fill: #dbe3f6; }
.col-cap { font-size: 11px; fill: #7b7e86; font-weight: 500; }
.empty-cap { font-size: 11.5px; fill: #a9abb1; }
.ov-circle { stroke: #ffffff; stroke-width: 2; opacity: .9; transition: opacity .15s; }
.svg-node:hover .ov-circle { opacity: 1; }
.ov-lbl { font-size: 10.5px; fill: #354055; pointer-events: none; }
.wg-empty-stage { color: var(--jc-ink-3); font-size: 13px; }

.node-detail {
  padding: 12px 16px;
  border-top: 1px solid var(--jc-line-2);
  background: #fcfbf9;
}
.nd-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.nd-top h4 { margin: 0 0 6px; font-size: 14.5px; color: var(--jc-ink); }
.nd-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.nd-actions { display: flex; gap: 6px; }
.nd-summary { margin: 8px 0 0; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.6; }
.nd-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
.tag { padding: 1px 7px; border-radius: 999px; background: var(--jc-brand-50); color: var(--jc-brand); font-size: 11px; }

/* Lint 体检报告 */
.lint-wrap { min-height: 360px; }
.lint-cta {
  text-align: center;
  padding: 56px 20px;
}
.lint-cta-icon {
  display: inline-grid;
  place-items: center;
  width: 60px;
  height: 60px;
  border-radius: 16px;
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  margin-bottom: 12px;
}
.lint-cta h4 { margin: 0 0 6px; font-size: 16px; }
.lint-cta p { margin: 0 auto 18px; max-width: 440px; color: var(--jc-ink-3); font-size: 13px; line-height: 1.65; }

.lint-hero {
  display: flex;
  align-items: center;
  gap: 20px;
  padding: 16px 20px;
  border: 1px solid var(--jc-line);
  border-radius: 12px;
  background: var(--jc-surface-2);
  margin-bottom: 14px;
}
.score-ring { position: relative; width: 88px; height: 88px; flex-shrink: 0; color: var(--jc-brand); }
.score-ring.up { color: var(--jc-up); }
.score-ring.warn { color: var(--jc-warn); }
.score-ring.down { color: var(--jc-down); }
.score-val {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
.score-val b { font-size: 22px; line-height: 1.1; }
.score-val small { font-size: 10.5px; color: var(--jc-ink-3); }
.lint-summary { flex: 1; min-width: 0; }
.lint-sum-hd { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.lint-sum-hd h4 { margin: 0; font-size: 15px; }
.lint-summary p { margin: 6px 0 8px; color: var(--jc-ink-2); font-size: 13px; line-height: 1.6; }
.lint-pills { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12.5px; color: var(--jc-ink-3); }
.lint-pills b { color: var(--jc-ink); }

.lint-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.lint-box {
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  padding: 12px 14px;
  background: var(--jc-surface);
}
.lint-box header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--jc-line-2);
}
.issue-list {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 185px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.issue-list li {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  padding: 5px 8px;
  border-radius: 7px;
  background: var(--jc-surface-2);
}
.il-stack { flex: 1; min-width: 0; display: flex; flex-direction: column; }
.il-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; color: var(--jc-ink); }
.issue-list small { color: var(--jc-ink-3); font-size: 11px; flex-shrink: 0; }
.il-act {
  flex-shrink: 0;
  border: 0;
  background: none;
  color: var(--jc-brand);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.il-act:hover { text-decoration: underline; }
.suggest-list { margin: 0; padding-left: 18px; font-size: 12.5px; color: var(--jc-ink-2); line-height: 1.75; }
.ok-note { margin: 6px 0 0; font-size: 12.5px; color: var(--jc-up); }

@media (max-width: 820px) {
  .wg-split { grid-template-columns: minmax(0, 1fr); }
  .wg-list-col { max-height: 220px; }
  .lint-grid { grid-template-columns: minmax(0, 1fr); }
  .lint-hero { flex-direction: column; align-items: flex-start; }
}
</style>
