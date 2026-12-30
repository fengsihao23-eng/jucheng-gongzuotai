<template>
  <div class="wb-wrap" :class="{ fullscreen }">
    <!-- 顶部极简专业工具栏 -->
    <div class="wb-toolbar">
      <div class="wb-tools-left">
        <div class="add-group" v-if="canEdit">
          <button v-for="t in creatableTypes" :key="t.key" type="button" class="add-pill" :class="`t-${t.key}`" @click="addNode(t.key)">
            + {{ t.label }}
          </button>
        </div>
        <el-button
          v-if="canEdit"
          size="small"
          :type="connectMode ? 'primary' : 'default'"
          @click="toggleConnectMode"
        >
          {{ connectMode ? (connectSourceId ? '请点目标节点…' : '连线中（点源节点）') : '连线模式' }}
        </el-button>
      </div>

      <div class="wb-tools-right">
        <div class="zoom-ctl">
          <el-button size="small" text @click="zoomBy(-0.12)">−</el-button>
          <span class="jc-num jc-small">{{ Math.round(viewport.zoom * 100) }}%</span>
          <el-button size="small" text @click="zoomBy(0.12)">+</el-button>
          <el-button size="small" text @click="fitView">适应画布</el-button>
        </div>
        <el-button v-if="canEdit" size="small" :loading="syncing" @click="syncFromMeeting">按结论重排</el-button>
        <el-button size="small" @click="fullscreen = !fullscreen">{{ fullscreen ? '退出全屏' : '全屏画布' }}</el-button>
        <el-button v-if="canEdit" size="small" type="primary" :loading="saving" @click="saveBoard">
          <span v-if="dirty" class="dirty-dot"></span>
          保存并联动同步
        </el-button>
      </div>
    </div>

    <!-- 主体：画布 + 右侧属性联动面板 -->
    <div class="wb-body">
      <div
        ref="canvasEl"
        class="wb-canvas"
        :class="{ panning: isPanning, connecting: connectMode }"
        @pointerdown="onCanvasPointerDown"
        @wheel.prevent="onWheel"
      >
        <!-- 列引导标签 -->
        <div class="wb-stage" :style="stageStyle">
          <div v-for="col in stageColumns" :key="col.key" class="stage-col-head" :style="{ left: `${col.x}px` }">
            <span>{{ col.step }}</span>
            <b>{{ col.title }}</b>
          </div>

          <!-- SVG 贝塞尔连线层 -->
          <svg class="wb-edges" width="2800" height="2000">
            <defs>
              <marker id="wb-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#8d9ac0" />
              </marker>
              <marker id="wb-arrow-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#1b3275" />
              </marker>
            </defs>
            <g v-for="edge in computedEdges" :key="edge.id" class="edge-group" @click.stop="onEdgeClick(edge)">
              <path :d="edge.d" class="edge-hit" />
              <path
                :d="edge.d"
                class="edge-line"
                :class="{ active: selectedEdgeId === edge.id || selectedNodeId === edge.source || selectedNodeId === edge.target }"
                :marker-end="selectedEdgeId === edge.id ? 'url(#wb-arrow-active)' : 'url(#wb-arrow)'"
              />
              <g v-if="edge.label" :transform="`translate(${edge.mx}, ${edge.my})`">
                <rect x="-32" y="-10" width="64" height="20" rx="10" class="edge-tag-bg" />
                <text text-anchor="middle" dominant-baseline="central" class="edge-tag-text">{{ edge.label }}</text>
              </g>
            </g>
          </svg>

          <!-- 可拖拽语义节点卡片 -->
          <div
            v-for="node in nodes"
            :key="node.id"
            class="wb-node"
            :class="[
              `type-${node.type}`,
              {
                selected: selectedNodeId === node.id,
                source: connectSourceId === node.id,
              }
            ]"
            :style="{
              left: `${node.x}px`,
              top: `${node.y}px`,
              width: `${node.width || 264}px`,
            }"
            @pointerdown.stop="onNodePointerDown($event, node)"
            @click.stop="onNodeClick(node)"
          >
            <div class="node-head">
              <span class="node-badge">{{ typeLabel(node.type) }}</span>
              <span v-if="node.priority && (node.type === 'action' || node.type === 'risk')" class="prio-dot" :class="`p-${node.priority}`">
                {{ prioLabel(node.priority) }}
              </span>
              <span v-else-if="node.status === 'confirmed' || node.status === 'archived' || node.status === 'done'" class="done-tag">
                {{ node.status === 'confirmed' ? '已确认' : '已落库' }}
              </span>
            </div>
            <div class="node-title">{{ node.title }}</div>
            <div v-if="node.content" class="node-content">{{ node.content }}</div>
            <div class="node-foot">
              <span v-if="node.owner" class="meta-chip">{{ node.owner }}</span>
              <span v-if="node.due_date" class="meta-chip jc-num">{{ node.due_date }}</span>
              <span v-if="node.type === 'action' && node.archive_target" class="meta-chip target">{{ targetLabel(node.archive_target) }}</span>
              <button
                v-if="node.transcript_ref"
                type="button"
                class="link-chip"
                @click.stop="$emit('jump-segment', node.transcript_ref)"
              >
                溯源原话 ↗
              </button>
              <button
                v-if="node.type === 'archive' && node.route"
                type="button"
                class="link-chip"
                @click.stop="$emit('open-route', node.route)"
              >
                直达业务 ↗
              </button>
            </div>
          </div>

          <div v-if="!nodes.length" class="wb-empty">
            <div class="wb-empty-title">方案白板尚未生成节点</div>
            <p class="jc-small jc-muted">可点击上方「+ 输入依据 / 方案洞察 / 核心决策 / 行动项」手动构建，或点击「按结论重排」一键从会议内容生成联动方案图。</p>
            <el-button v-if="canEdit" type="primary" @click="syncFromMeeting">从会议结论一键生成方案白板</el-button>
          </div>
        </div>
      </div>

      <!-- 右侧联动属性检查器 -->
      <aside class="wb-inspector" v-if="selectedNode || selectedEdge">
        <template v-if="selectedNode">
          <div class="ins-head">
            <strong>节点联动属性</strong>
            <el-button size="small" text @click="selectedNodeId = ''">关闭</el-button>
          </div>
          <div class="ins-body">
            <div class="ins-tip">
              修改 <b>核心决策 / 风险阻塞 / 行动项</b> 节点并保存后，将自动双向同步至会议结构化结论与待办清单。
            </div>
            <label class="ins-label">节点语义类型</label>
            <el-select v-model="selectedNode.type" :disabled="!canEdit || selectedNode.type === 'archive'" style="width: 100%" @change="markDirty">
              <el-option v-for="t in creatableTypes" :key="t.key" :value="t.key" :label="t.label" />
            </el-select>

            <label class="ins-label">标题</label>
            <el-input v-model="selectedNode.title" :disabled="!canEdit" maxlength="200" @input="markDirty" />

            <label class="ins-label">详细方案 / 依据说明</label>
            <el-input v-model="selectedNode.content" type="textarea" :rows="4" :disabled="!canEdit" maxlength="2000" @input="markDirty" />

            <template v-if="selectedNode.type === 'decision' || selectedNode.type === 'action'">
              <label class="ins-label">责任人</label>
              <el-select
                v-model="selectedNode.owner_id"
                filterable
                clearable
                placeholder="匹配系统成员"
                :disabled="!canEdit"
                style="width: 100%"
                @change="onOwnerChange"
              >
                <el-option v-for="u in users" :key="u.id" :value="u.id" :label="u.name + (u.department ? ` · ${u.department}` : '')" />
              </el-select>
            </template>

            <template v-if="selectedNode.type === 'action'">
              <div class="ins-two">
                <div>
                  <label class="ins-label">截止日期</label>
                  <el-date-picker
                    v-model="selectedNode.due_date"
                    type="date"
                    value-format="YYYY-MM-DD"
                    placeholder="选择日期"
                    :disabled="!canEdit"
                    style="width: 100%"
                    @change="markDirty"
                  />
                </div>
                <div>
                  <label class="ins-label">优先级</label>
                  <el-select v-model="selectedNode.priority" :disabled="!canEdit" style="width: 100%" @change="markDirty">
                    <el-option label="高优先级" value="high" />
                    <el-option label="中优先级" value="medium" />
                    <el-option label="低优先级" value="low" />
                  </el-select>
                </div>
              </div>
              <label class="ins-label">推荐归档模块</label>
              <el-select v-model="selectedNode.archive_target" :disabled="!canEdit" style="width: 100%" @change="markDirty">
                <el-option label="任务模块（运营任务）" value="tasks" />
                <el-option label="项目模块（里程碑/进展）" value="project" />
                <el-option label="知识库模块" value="kb" />
                <el-option label="运营模块（进展/学校）" value="operations" />
              </el-select>
            </template>

            <template v-if="selectedNode.type === 'risk'">
              <label class="ins-label">风险等级</label>
              <el-select v-model="selectedNode.priority" :disabled="!canEdit" style="width: 100%" @change="markDirty">
                <el-option label="高风险" value="high" />
                <el-option label="中风险" value="medium" />
                <el-option label="低风险" value="low" />
              </el-select>
            </template>

            <label class="ins-label">关联会议原话（转写时间轴溯源）</label>
            <el-select
              v-model="selectedNode.transcript_ref"
              clearable
              filterable
              placeholder="关联转写片段"
              :disabled="!canEdit"
              style="width: 100%"
              @change="markDirty"
            >
              <el-option
                v-for="seg in segments"
                :key="seg.id"
                :value="seg.id"
                :label="`[${fmtSec(seg.start)}] ${seg.text.slice(0, 32)}`"
              />
            </el-select>
            <el-button
              v-if="selectedNode.transcript_ref"
              size="small"
              plain
              type="primary"
              @click="$emit('jump-segment', selectedNode.transcript_ref)"
            >
              跳转到对应原话并播放录音
            </el-button>

            <div class="ins-actions" v-if="canEdit && selectedNode.type !== 'archive'">
              <el-button size="small" type="danger" plain @click="removeNode(selectedNode.id)">删除该节点</el-button>
            </div>
          </div>
        </template>

        <template v-else-if="selectedEdge">
          <div class="ins-head">
            <strong>连线关系</strong>
            <el-button size="small" text @click="selectedEdgeId = ''">关闭</el-button>
          </div>
          <div class="ins-body">
            <label class="ins-label">关系标注</label>
            <el-input v-model="selectedEdge.label" :disabled="!canEdit" placeholder="例如：输入支撑 / 形成决策 / 落地执行" @input="markDirty" />
            <div class="ins-actions" v-if="canEdit">
              <el-button size="small" type="danger" plain @click="removeEdge(selectedEdge.id)">删除此连线</el-button>
            </div>
          </div>
        </template>
      </aside>
    </div>
  </div>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import api from '@/api/client'

const props = defineProps({
  meeting: { type: Object, required: true },
  users: { type: Array, default: () => [] },
  canEdit: { type: Boolean, default: false },
})
const emit = defineEmits(['updated', 'jump-segment', 'open-route'])

const creatableTypes = [
  { key: 'input', label: '输入依据' },
  { key: 'insight', label: '方案洞察' },
  { key: 'decision', label: '核心决策' },
  { key: 'risk', label: '风险阻塞' },
  { key: 'action', label: '行动项' },
]

const stageColumns = [
  { key: 'input', step: '01', title: '会议输入 · 原话证据', x: 48 },
  { key: 'insight', step: '02', title: 'AI 洞察 · 方案推演', x: 368 },
  { key: 'decision', step: '03', title: '核心决策 · 风险识别', x: 688 },
  { key: 'action', step: '04', title: '行动项 · 责任落地', x: 1008 },
  { key: 'archive', step: '05', title: '已归档去向', x: 1328 },
]

const canvasEl = ref(null)
const nodes = ref([])
const edges = ref([])
const viewport = reactive({ x: 12, y: 12, zoom: 0.88 })
const selectedNodeId = ref('')
const selectedEdgeId = ref('')
const connectMode = ref(false)
const connectSourceId = ref('')
const dirty = ref(false)
const saving = ref(false)
const syncing = ref(false)
const fullscreen = ref(false)
const isPanning = ref(false)

let dragState = null

const segments = computed(() => props.meeting?.transcript_segments || [])
const selectedNode = computed(() => nodes.value.find(n => n.id === selectedNodeId.value) || null)
const selectedEdge = computed(() => edges.value.find(e => e.id === selectedEdgeId.value) || null)
const stageStyle = computed(() => ({
  transform: `translate(${viewport.x}px, ${viewport.y}px) scale(${viewport.zoom})`,
}))

const computedEdges = computed(() => {
  const byId = Object.fromEntries(nodes.value.map(n => [n.id, n]))
  return edges.value.map((e) => {
    const src = byId[e.source]
    const tgt = byId[e.target]
    if (!src || !tgt) return null
    const sx = (src.x || 0) + (src.width || 264)
    const sy = (src.y || 0) + 56
    const tx = tgt.x || 0
    const ty = (tgt.y || 0) + 56
    const dx = Math.max(48, Math.abs(tx - sx) * 0.48)
    const d = `M ${sx} ${sy} C ${sx + dx} ${sy}, ${tx - dx} ${ty}, ${tx} ${ty}`
    return { ...e, d, mx: (sx + tx) / 2, my: (sy + ty) / 2 }
  }).filter(Boolean)
})

const typeLabel = t => ({ input: '输入依据', insight: '方案洞察', decision: '核心决策', risk: '风险阻塞', action: '行动项', archive: '已归档' }[t] || t)
const prioLabel = p => ({ high: '高', medium: '中', low: '低' }[p] || p)
const targetLabel = t => ({ tasks: '→ 任务', project: '→ 项目', kb: '→ 知识库', operations: '→ 运营' }[t] || t)

function fmtSec(sec) {
  const s = Math.max(0, Math.floor(sec || 0))
  const m = Math.floor(s / 60)
  const r = s % 60
  return `${String(m).padStart(2, '0')}:${String(r).padStart(2, '0')}`
}

function hydrateFromProps() {
  const wb = props.meeting?.whiteboard || {}
  nodes.value = JSON.parse(JSON.stringify(wb.nodes || []))
  edges.value = JSON.parse(JSON.stringify(wb.edges || []))
  if (wb.viewport) {
    viewport.x = Number(wb.viewport.x || 0)
    viewport.y = Number(wb.viewport.y || 0)
    viewport.zoom = Number(wb.viewport.zoom || 0.88)
  } else {
    viewport.x = 12
    viewport.y = 12
    viewport.zoom = 0.86
  }
  dirty.value = false
  if (selectedNodeId.value && !nodes.value.some(n => n.id === selectedNodeId.value)) {
    selectedNodeId.value = ''
  }
}

watch(() => [props.meeting?.id, props.meeting?.revision], hydrateFromProps, { immediate: true })

function markDirty() { dirty.value = true }

function zoomBy(delta) {
  viewport.zoom = Math.max(0.4, Math.min(1.6, Number((viewport.zoom + delta).toFixed(2))))
}

function onWheel(e) {
  if (e.ctrlKey || e.metaKey) {
    zoomBy(e.deltaY > 0 ? -0.08 : 0.08)
  } else {
    viewport.x -= e.deltaX
    viewport.y -= e.deltaY
  }
}

function fitView() {
  const el = canvasEl.value
  if (!el || !nodes.value.length) {
    viewport.x = 12; viewport.y = 12; viewport.zoom = 0.88
    return
  }
  const minX = Math.min(...nodes.value.map(n => n.x)) - 24
  const minY = Math.min(...nodes.value.map(n => n.y)) - 42
  const maxX = Math.max(...nodes.value.map(n => n.x + (n.width || 264))) + 48
  const maxY = Math.max(...nodes.value.map(n => n.y + 150)) + 48
  const zx = el.clientWidth / Math.max(400, maxX - minX)
  const zy = el.clientHeight / Math.max(300, maxY - minY)
  const z = Math.max(0.45, Math.min(1.05, Math.min(zx, zy)))
  viewport.zoom = Number(z.toFixed(2))
  viewport.x = Math.round(-minX * z + 16)
  viewport.y = Math.round(-minY * z + 16)
}

function onCanvasPointerDown(e) {
  selectedNodeId.value = ''
  selectedEdgeId.value = ''
  connectSourceId.value = ''
  isPanning.value = true
  dragState = {
    kind: 'pan',
    startX: e.clientX,
    startY: e.clientY,
    origX: viewport.x,
    origY: viewport.y,
  }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
}

function onNodePointerDown(e, node) {
  if (connectMode.value) return
  selectedNodeId.value = node.id
  selectedEdgeId.value = ''
  if (!props.canEdit) return
  dragState = {
    kind: 'node',
    node,
    startX: e.clientX,
    startY: e.clientY,
    origX: node.x,
    origY: node.y,
    moved: false,
  }
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
}

function onPointerMove(e) {
  if (!dragState) return
  const dx = e.clientX - dragState.startX
  const dy = e.clientY - dragState.startY
  if (dragState.kind === 'pan') {
    viewport.x = Math.round(dragState.origX + dx)
    viewport.y = Math.round(dragState.origY + dy)
  } else if (dragState.kind === 'node') {
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) dragState.moved = true
    dragState.node.x = Math.round((dragState.origX + dx / viewport.zoom) / 12) * 12
    dragState.node.y = Math.round((dragState.origY + dy / viewport.zoom) / 12) * 12
  }
}

function onPointerUp() {
  if (dragState?.kind === 'node' && dragState.moved) dirty.value = true
  dragState = null
  isPanning.value = false
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
}

function toggleConnectMode() {
  connectMode.value = !connectMode.value
  connectSourceId.value = ''
}

function onNodeClick(node) {
  if (!connectMode.value) {
    selectedNodeId.value = node.id
    selectedEdgeId.value = ''
    return
  }
  if (!connectSourceId.value) {
    connectSourceId.value = node.id
    return
  }
  if (connectSourceId.value === node.id) {
    connectSourceId.value = ''
    return
  }
  const exists = edges.value.some(e => e.source === connectSourceId.value && e.target === node.id)
  if (!exists) {
    const labelMap = { insight: '方案推演', decision: '形成决策', risk: '关联风险', action: '落地执行', archive: '归档去向' }
    edges.value.push({
      id: `edge-${Date.now().toString(36)}`,
      source: connectSourceId.value,
      target: node.id,
      label: labelMap[node.type] || '关联',
      kind: 'flow',
    })
    dirty.value = true
  }
  connectSourceId.value = ''
}

function onEdgeClick(edge) {
  selectedEdgeId.value = edge.id
  selectedNodeId.value = ''
}

function addNode(type, preset = {}) {
  const colX = { input: 48, insight: 368, decision: 688, risk: 688, action: 1008 }[type] || 368
  const sameCol = nodes.value.filter(n => Math.abs((n.x || 0) - colX) < 120)
  const nextY = sameCol.length ? Math.max(...sameCol.map(n => n.y)) + 166 : 64
  const nid = `wb-${type}-${Date.now().toString(36).slice(-5)}`
  const node = {
    id: nid,
    type,
    title: preset.title || `新建${typeLabel(type)}`,
    content: preset.content || '',
    x: colX,
    y: nextY,
    width: 268,
    status: type === 'decision' ? 'proposed' : 'active',
    owner: preset.owner || '',
    owner_id: preset.owner_id || null,
    due_date: preset.due_date || '',
    priority: 'medium',
    archive_target: 'tasks',
    transcript_ref: preset.transcript_ref || '',
    pinned: true,
  }
  nodes.value.push(node)
  selectedNodeId.value = nid
  dirty.value = true
}

function removeNode(id) {
  nodes.value = nodes.value.filter(n => n.id !== id)
  edges.value = edges.value.filter(e => e.source !== id && e.target !== id)
  selectedNodeId.value = ''
  dirty.value = true
}

function removeEdge(id) {
  edges.value = edges.value.filter(e => e.id !== id)
  selectedEdgeId.value = ''
  dirty.value = true
}

function onOwnerChange(uid) {
  if (!selectedNode.value) return
  const u = props.users.find(x => x.id === uid)
  selectedNode.value.owner = u ? u.name : ''
  markDirty()
}

async function saveBoard() {
  if (!props.meeting?.id || saving.value) return
  saving.value = true
  try {
    const updated = await api.put(`/meetings/${props.meeting.id}/whiteboard`, {
      whiteboard: {
        nodes: nodes.value,
        edges: edges.value,
        viewport: { ...viewport },
      },
      expected_revision: props.meeting.revision,
    })
    dirty.value = false
    ElMessage.success('方案白板已保存，并与会议决策/风险/行动项双向同步')
    emit('updated', updated)
  } finally {
    saving.value = false
  }
}

async function syncFromMeeting() {
  if (!props.meeting?.id || syncing.value) return
  syncing.value = true
  try {
    const updated = await api.post(`/meetings/${props.meeting.id}/whiteboard/sync`, { reset_layout: true })
    dirty.value = false
    ElMessage.success('已按当前会议结论自动同步并重新排版')
    emit('updated', updated)
    requestAnimationFrame(fitView)
  } finally {
    syncing.value = false
  }
}

function onKeydown(e) {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's' && dirty.value && props.canEdit) {
    e.preventDefault()
    saveBoard()
  }
  if (e.key === 'Escape' && fullscreen.value) fullscreen.value = false
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
})

defineExpose({ addNode, saveBoard, fitView })
</script>

<style scoped>
.wb-wrap {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--jc-line);
  border-radius: 12px;
  background: #fbfaf7;
  overflow: hidden;
  min-height: 600px;
}
.wb-wrap.fullscreen {
  position: fixed;
  inset: 16px;
  z-index: 2100;
  box-shadow: 0 24px 64px rgba(29, 31, 36, 0.24);
}
.wb-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 14px;
  background: #fff;
  border-bottom: 1px solid var(--jc-line);
}
.wb-tools-left, .wb-tools-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.add-group { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.add-pill {
  border: 1px solid var(--jc-line);
  background: var(--jc-surface-2);
  color: var(--jc-ink-2);
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.14s ease;
}
.add-pill:hover { border-color: var(--jc-brand); color: var(--jc-brand); background: var(--jc-brand-50); }
.add-pill.t-decision:hover { border-color: var(--jc-up); color: var(--jc-up); background: var(--jc-up-bg); }
.add-pill.t-risk:hover { border-color: var(--jc-down); color: var(--jc-down); background: var(--jc-down-bg); }
.add-pill.t-action:hover { border-color: var(--jc-warn); color: var(--jc-warn); background: var(--jc-warn-bg); }

.zoom-ctl { display: flex; align-items: center; gap: 2px; border: 1px solid var(--jc-line-2); border-radius: 6px; padding: 0 4px; background: var(--jc-surface-2); }
.dirty-dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #f3c86b; margin-right: 6px; }

.wb-body { position: relative; flex: 1; display: flex; min-height: 540px; }
.wb-canvas {
  position: relative;
  flex: 1;
  overflow: hidden;
  cursor: grab;
  background-color: #f9f7f2;
  background-image: radial-gradient(#dbd5c9 1px, transparent 1px);
  background-size: 22px 22px;
  user-select: none;
}
.wb-canvas.panning { cursor: grabbing; }
.wb-canvas.connecting { cursor: crosshair; }

.wb-stage {
  position: absolute;
  inset: 0;
  transform-origin: 0 0;
}
.stage-col-head {
  position: absolute;
  top: 14px;
  width: 268px;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.84);
  border: 1px solid var(--jc-line-2);
  font-size: 12px;
  color: var(--jc-ink-2);
  pointer-events: none;
}
.stage-col-head span {
  font-size: 11px;
  font-weight: 700;
  color: var(--jc-brand);
  background: var(--jc-brand-50);
  padding: 1px 6px;
  border-radius: 4px;
}

.wb-edges {
  position: absolute;
  top: 0;
  left: 0;
  pointer-events: none;
  overflow: visible;
}
.edge-group { pointer-events: auto; cursor: pointer; }
.edge-hit { fill: none; stroke: transparent; stroke-width: 14; }
.edge-line { fill: none; stroke: #b6bfd4; stroke-width: 1.8; transition: stroke 0.15s ease, stroke-width 0.15s ease; }
.edge-line.active, .edge-group:hover .edge-line { stroke: var(--jc-brand); stroke-width: 2.4; }
.edge-tag-bg { fill: #ffffff; stroke: #e3dfd6; stroke-width: 1; }
.edge-tag-text { font-size: 10.5px; fill: #696d76; font-family: var(--jc-font); }

.wb-node {
  position: absolute;
  background: #ffffff;
  border: 1px solid var(--jc-line);
  border-top: 3px solid var(--jc-brand);
  border-radius: 10px;
  padding: 11px 13px;
  box-shadow: 0 3px 12px rgba(29, 31, 36, 0.06);
  cursor: move;
  display: grid;
  gap: 6px;
  transition: box-shadow 0.15s ease, border-color 0.15s ease;
}
.wb-node:hover { box-shadow: 0 8px 22px rgba(29, 31, 36, 0.1); }
.wb-node.selected { outline: 2px solid var(--jc-brand); outline-offset: 2px; }
.wb-node.source { outline: 2px dashed var(--jc-down); outline-offset: 2px; }

.wb-node.type-input { border-top-color: #6b7280; }
.wb-node.type-insight { border-top-color: #1b3275; }
.wb-node.type-decision { border-top-color: #2f6b4f; }
.wb-node.type-risk { border-top-color: #a63d32; background: #fffbfa; }
.wb-node.type-action { border-top-color: #b0894f; }
.wb-node.type-archive { border-top-color: #3d7a61; background: #f6fbf8; }

.node-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.node-badge { font-size: 11px; font-weight: 600; color: var(--jc-ink-3); letter-spacing: 0.03em; }
.prio-dot { font-size: 11px; padding: 1px 7px; border-radius: 999px; font-weight: 600; }
.prio-dot.p-high { background: var(--jc-down-bg); color: var(--jc-down); }
.prio-dot.p-medium { background: var(--jc-warn-bg); color: var(--jc-warn); }
.prio-dot.p-low { background: var(--jc-info-bg); color: var(--jc-info); }
.done-tag { font-size: 11px; padding: 1px 7px; border-radius: 999px; background: var(--jc-up-bg); color: var(--jc-up); font-weight: 600; }

.node-title { font-size: 13.5px; font-weight: 600; color: var(--jc-ink); line-height: 1.45; }
.node-content {
  font-size: 12px; color: var(--jc-ink-2); line-height: 1.55;
  display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden;
  white-space: pre-wrap;
}
.node-foot { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; padding-top: 4px; border-top: 1px solid var(--jc-line-2); }
.meta-chip { font-size: 11px; color: var(--jc-ink-2); background: var(--jc-surface-2); border: 1px solid var(--jc-line-2); border-radius: 4px; padding: 1px 6px; }
.meta-chip.target { color: var(--jc-brand); background: var(--jc-brand-50); border-color: transparent; }
.link-chip {
  border: 0; background: none; color: var(--jc-brand); font-size: 11.5px; font-weight: 500;
  padding: 0 2px; cursor: pointer; margin-left: auto;
}
.link-chip:hover { text-decoration: underline; }

.wb-empty {
  position: absolute; top: 120px; left: 80px; width: 420px;
  background: #fff; border: 1px solid var(--jc-line); border-radius: 12px; padding: 24px;
  text-align: center; box-shadow: var(--jc-shadow);
}
.wb-empty-title { font-size: 15px; font-weight: 600; margin-bottom: 8px; }

.wb-inspector {
  width: 320px;
  flex-shrink: 0;
  background: #fff;
  border-left: 1px solid var(--jc-line);
  display: flex;
  flex-direction: column;
  max-height: 620px;
  overflow-y: auto;
}
.wb-wrap.fullscreen .wb-inspector { max-height: none; }
.ins-head {
  display: flex; align-items: center; justify-content: space-between;
  padding: 12px 14px; border-bottom: 1px solid var(--jc-line-2);
}
.ins-body { padding: 14px; display: grid; gap: 10px; }
.ins-tip { font-size: 12px; line-height: 1.55; color: var(--jc-brand); background: var(--jc-brand-50); padding: 8px 10px; border-radius: 8px; }
.ins-label { font-size: 12px; color: var(--jc-ink-3); font-weight: 500; margin-top: 2px; }
.ins-two { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.ins-actions { padding-top: 10px; border-top: 1px solid var(--jc-line-2); display: flex; justify-content: flex-end; }

@media (max-width: 960px) {
  .wb-body { flex-direction: column; }
  .wb-canvas { min-height: 460px; }
  .wb-inspector { width: 100%; border-left: 0; border-top: 1px solid var(--jc-line); max-height: none; }
}
</style>
