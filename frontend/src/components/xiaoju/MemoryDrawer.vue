<!-- U14 · 个人长期记忆管理抽屉：调用 GET/POST/DELETE /assistant/memory，仅本人账号隔离生效 -->
<template>
  <el-drawer
    v-model="visible"
    direction="rtl"
    size="min(520px, 100vw)"
    append-to-body
    class="memory-drawer"
    @open="loadMemories"
  >
    <template #header>
      <div class="md-hd">
        <div class="md-title-row">
          <b>个人长期记忆</b>
          <StatusPill :text="enabledModel ? '已启用' : '已暂停'" :tone="enabledModel ? 'up' : ''" dot />
        </div>
        <small>仅对你本人账号生效，帮助小聚记住你的工作习惯与汇报口径</small>
      </div>
    </template>

    <div class="md-shell">
      <!-- 顶部开关 + 新增按钮 -->
      <div class="md-switch-card">
        <div class="md-switch-info">
          <b>对话中自动参考长期记忆</b>
          <small>关闭后，小聚仅依据当前对话与工作台权限作答</small>
        </div>
        <el-switch v-model="enabledModel" />
      </div>

      <el-alert
        v-if="serviceNotice"
        type="info"
        :closable="false"
        show-icon
        :title="serviceNotice"
      />

      <!-- 分类筛选与搜索 -->
      <div class="md-controls">
        <div class="md-cats" role="tablist" aria-label="记忆分类筛选">
          <button
            type="button"
            class="cat-pill"
            :class="{ on: activeCat === '' }"
            @click="activeCat = ''"
          >全部 <span class="jc-num">{{ memories.length }}</span></button>
          <button
            v-for="c in CATEGORIES"
            :key="c.key"
            type="button"
            class="cat-pill"
            :class="{ on: activeCat === c.key }"
            @click="activeCat = c.key"
          >{{ c.label }} <span class="jc-num">{{ countByCat(c.key) }}</span></button>
        </div>

        <div class="md-search-row">
          <el-input v-model="keyword" size="small" clearable placeholder="搜索记忆内容…" :prefix-icon="Search" />
          <el-button size="small" type="primary" :icon="Plus" @click="openEditor(null)">新增记忆</el-button>
        </div>
      </div>

      <!-- 内联新增 / 编辑表单 -->
      <section v-if="editing" class="md-editor">
        <div class="ed-hd">
          <b>{{ form.id ? '编辑记忆' : '新增个人记忆' }}</b>
          <button type="button" class="ed-close" aria-label="关闭编辑" @click="editing = false">×</button>
        </div>
        <div class="ed-row">
          <el-select v-model="form.category" size="small" style="width: 140px">
            <el-option v-for="c in CATEGORIES" :key="c.key" :value="c.key" :label="c.label" />
          </el-select>
          <el-checkbox v-model="form.pinned">置顶优先参考</el-checkbox>
        </div>
        <el-input
          v-model="form.mem_key"
          size="small"
          maxlength="80"
          placeholder="记忆主题标题（如：周报汇报口径、重点关注项目；留空将自动从正文提炼）"
        />
        <el-input
          v-model="form.content"
          type="textarea"
          :rows="3"
          maxlength="500"
          show-word-limit
          placeholder="例如：汇报金额统一保留两位小数并使用万元单位；重点关注南沙智慧校园项目回款进度。"
        />
        <div class="ed-ops">
          <el-button size="small" @click="editing = false">取消</el-button>
          <el-button size="small" type="primary" :loading="saving" :disabled="!form.content.trim()" @click="saveMemory">
            {{ form.id ? '保存修改' : '保存记忆' }}
          </el-button>
        </div>
      </section>

      <!-- 记忆列表 -->
      <div v-loading="loading" class="md-list">
        <article
          v-for="item in filteredList"
          :key="item.id"
          class="mem-card"
          :class="{ pinned: item.pinned }"
        >
          <div class="mem-top">
            <StatusPill :text="catLabel(item.category)" tone="brand" />
            <b v-if="item.mem_key" class="mem-key">{{ item.mem_key }}</b>
            <span v-if="item.pinned" class="pin-badge">已置顶</span>
            <span v-if="item.source_label" class="mem-src">{{ item.source_label }}</span>
            <span class="sp" />
            <div class="mem-ops">
              <button
                type="button"
                class="op-ic"
                :class="{ active: item.pinned }"
                :title="item.pinned ? '取消置顶' : '置顶'"
                :aria-label="item.pinned ? '取消置顶' : '置顶'"
                @click="togglePin(item)"
              >
                <el-icon><component :is="item.pinned ? StarFilled : Star" /></el-icon>
              </button>
              <button type="button" class="op-ic" title="编辑" aria-label="编辑记忆" @click="openEditor(item)">
                <el-icon><Edit /></el-icon>
              </button>
              <button type="button" class="op-ic danger" title="删除" aria-label="删除记忆" @click="removeOne(item)">
                <el-icon><Delete /></el-icon>
              </button>
            </div>
          </div>
          <p class="mem-content">{{ item.content }}</p>
          <div class="mem-foot">
            <span v-if="item.updated_at">更新于 {{ formatTime(item.updated_at) }}</span>
            <span v-else-if="item.created_at">记录于 {{ formatTime(item.created_at) }}</span>
          </div>
        </article>

        <div v-if="!filteredList.length && !loading" class="md-empty">
          <p>{{ memories.length ? '当前筛选条件下没有匹配的记忆' : '还没有个人长期记忆' }}</p>
          <small>点击「新增记忆」记录你的汇报口径、常用术语或关注项目，后续对话中自动沿用。</small>
        </div>
      </div>

      <!-- 底部操作栏 -->
      <footer class="md-ft">
        <span class="jc-muted jc-small">共 {{ memories.length }} 条 · 严格账号隔离</span>
        <el-button
          v-if="memories.length"
          size="small"
          type="danger"
          plain
          :loading="clearing"
          @click="clearAll"
        >一键清空全部</el-button>
      </footer>
    </div>
  </el-drawer>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Delete, Edit, Plus, Search, Star, StarFilled } from '@element-plus/icons-vue'
import api from '@/api/client'
import { datetime as formatTime } from '@/utils/format'

const CATEGORIES = [
  { key: 'preference', label: '工作偏好', aliases: ['工作偏好', 'style', 'habit'] },
  { key: 'focus_project', label: '关注项目', aliases: ['关注项目', 'project', 'projects', 'focus'] },
  { key: 'report_style', label: '汇报风格', aliases: ['汇报风格', '汇报口径', 'reporting', 'report', 'metric'] },
  { key: 'terminology', label: '常用术语', aliases: ['常用术语', '术语', 'term', 'glossary'] },
  { key: 'workflow', label: '工作流程', aliases: ['工作流程', '流程', 'process', 'rule'] },
]

const props = defineProps({
  modelValue: Boolean,
  enabled: { type: Boolean, default: true },
})
const emit = defineEmits(['update:modelValue', 'update:enabled', 'changed'])

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})
const enabledModel = computed({
  get: () => props.enabled,
  set: (v) => emit('update:enabled', v),
})

const loading = ref(false)
const saving = ref(false)
const clearing = ref(false)
const serviceNotice = ref('')
const memories = ref([])
const activeCat = ref('')
const keyword = ref('')
const editing = ref(false)
const form = reactive({ id: null, mem_key: '', category: 'preference', content: '', pinned: false })

function normalizeCategory(raw) {
  const s = String(raw || '').trim().toLowerCase()
  const hit = CATEGORIES.find(c => c.key === s || c.label === raw || c.aliases.includes(s))
  return hit ? hit.key : 'preference'
}

function catLabel(key) {
  return CATEGORIES.find(c => c.key === key)?.label || key || '工作偏好'
}

function normalizeItem(raw, idx = 0) {
  return {
    id: raw.id ?? raw.memory_id ?? `m-${idx}`,
    mem_key: raw.mem_key || raw.key || '',
    category: normalizeCategory(raw.category || raw.kind || raw.type),
    content: raw.content || raw.text || raw.value || '',
    pinned: Boolean(raw.pinned || raw.is_pinned),
    source_label: ['auto', 'assistant'].includes(raw.source) ? '对话自动沉淀' : raw.source === 'manual' ? '手动添加' : (raw.source_label || ''),
    created_at: raw.created_at || '',
    updated_at: raw.updated_at || '',
  }
}

const countByCat = (key) => memories.value.filter(m => m.category === key).length

const filteredList = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return [...memories.value]
    .filter((m) => {
      if (activeCat.value && m.category !== activeCat.value) return false
      if (kw && !m.content.toLowerCase().includes(kw) && !(m.mem_key || '').toLowerCase().includes(kw) && !catLabel(m.category).toLowerCase().includes(kw)) return false
      return true
    })
    .sort((a, b) => Number(b.pinned) - Number(a.pinned))
})

async function loadMemories() {
  loading.value = true
  serviceNotice.value = ''
  try {
    const res = await api.get('/assistant/memory', null, { silent: true })
    const list = Array.isArray(res) ? res : (res?.items || res?.memories || [])
    memories.value = list.map((item, idx) => normalizeItem(item, idx)).filter(m => m.content)
  } catch (err) {
    memories.value = []
    serviceNotice.value = err?.message || '读取个人长期记忆失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

function openEditor(item) {
  if (item) {
    form.id = item.id
    form.mem_key = item.mem_key || ''
    form.category = item.category
    form.content = item.content
    form.pinned = Boolean(item.pinned)
  } else {
    form.id = null
    form.mem_key = ''
    form.category = activeCat.value || 'preference'
    form.content = ''
    form.pinned = false
  }
  editing.value = true
}

function deriveKey(text) {
  const first = String(text || '').split(/\n+/)[0]?.trim() || ''
  return first.replace(/^[-*#•·\s]+/, '').slice(0, 24) || catLabel(form.category)
}

async function saveMemory() {
  const content = form.content.trim()
  if (!content || saving.value) return
  const memKey = form.mem_key.trim() || deriveKey(content)
  saving.value = true
  try {
    const payload = {
      mem_key: memKey,
      category: form.category,
      content,
      pinned: form.pinned,
    }
    if (form.id) {
      await api.patch(`/assistant/memory/${form.id}`, payload, { silent: true })
      ElMessage.success('记忆已更新')
    } else {
      await api.post('/assistant/memory', payload, { silent: true })
      ElMessage.success('已保存个人记忆')
    }
    editing.value = false
    await loadMemories()
    emit('changed', memories.value.length)
  } catch (err) {
    ElMessage.warning(err?.message || '暂无法保存记忆，请检查内容后重试')
  } finally {
    saving.value = false
  }
}

async function togglePin(item) {
  const nextPinned = !item.pinned
  try {
    await api.patch(`/assistant/memory/${item.id}`, { pinned: nextPinned }, { silent: true })
    item.pinned = nextPinned
    ElMessage.success(nextPinned ? '已置顶' : '已取消置顶')
  } catch (err) {
    ElMessage.warning(err?.message || '置顶操作暂不可用')
  }
}

async function removeOne(item) {
  try {
    await ElMessageBox.confirm('删除后小聚将不再参考这条长期记忆，确定删除？', '删除记忆', { type: 'warning' })
  } catch { return }
  try {
    await api.del(`/assistant/memory/${item.id}`, null, { silent: true })
    memories.value = memories.value.filter(m => m.id !== item.id)
    ElMessage.success('已删除')
    emit('changed', memories.value.length)
  } catch (err) {
    ElMessage.warning(err?.message || '删除失败，请稍后重试')
  }
}

async function clearAll() {
  try {
    await ElMessageBox.confirm('确定一键清空你的全部个人长期记忆？清空后不可恢复。', '清空长期记忆', {
      type: 'warning',
      confirmButtonText: '确定清空',
      cancelButtonText: '取消',
    })
  } catch { return }
  clearing.value = true
  try {
    await api.del('/assistant/memory', null, { silent: true })
    memories.value = []
    ElMessage.success('已清空全部个人长期记忆')
    emit('changed', 0)
  } catch (err) {
    ElMessage.warning(err?.message || '清空失败，请稍后重试')
  } finally {
    clearing.value = false
  }
}
</script>

<style scoped>
.md-hd { display: flex; flex-direction: column; gap: 3px; }
.md-title-row { display: flex; align-items: center; gap: 8px; }
.md-title-row b { font-size: 16px; color: var(--jc-ink); }
.md-hd small { font-size: 12px; color: var(--jc-ink-3); font-weight: 400; }

.md-shell {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
}
.md-switch-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface-2);
}
.md-switch-info b { display: block; font-size: 13.5px; color: var(--jc-ink); }
.md-switch-info small { display: block; margin-top: 2px; font-size: 11.5px; color: var(--jc-ink-3); }

.md-controls { display: flex; flex-direction: column; gap: 8px; }
.md-cats { display: flex; flex-wrap: wrap; gap: 6px; }
.cat-pill {
  padding: 4px 10px;
  border: 1px solid var(--jc-line);
  border-radius: 999px;
  background: var(--jc-surface);
  color: var(--jc-ink-2);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}
.cat-pill.on {
  border-color: var(--jc-brand);
  background: var(--jc-brand-50);
  color: var(--jc-brand);
  font-weight: 500;
}
.cat-pill span { margin-left: 3px; opacity: .75; }
.md-search-row { display: flex; gap: 8px; }

.md-editor {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid var(--jc-brand-100);
  border-radius: 10px;
  background: #f9fbff;
}
.ed-hd { display: flex; align-items: center; justify-content: space-between; font-size: 13px; }
.ed-close { border: 0; background: none; font-size: 18px; color: var(--jc-ink-3); cursor: pointer; line-height: 1; }
.ed-row { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.ed-ops { display: flex; justify-content: flex-end; gap: 8px; }

.md-list {
  flex: 1;
  min-height: 160px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 2px;
}
.mem-card {
  padding: 11px 13px;
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  background: var(--jc-surface);
  transition: border-color .14s;
}
.mem-card:hover { border-color: var(--jc-brand-100); }
.mem-card.pinned {
  border-left: 3px solid var(--jc-brand);
  background: #fcfdff;
}
.mem-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
}
.mem-key {
  font-size: 13px;
  font-weight: 600;
  color: var(--jc-ink);
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pin-badge {
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--jc-warn-bg);
  color: var(--jc-warn);
  font-size: 10.5px;
  font-weight: 500;
}
.mem-src { font-size: 11px; color: var(--jc-ink-3); }
.sp { flex: 1; }
.mem-ops { display: flex; align-items: center; gap: 2px; }
.op-ic {
  display: grid;
  place-items: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--jc-ink-3);
  cursor: pointer;
}
.op-ic:hover { background: var(--jc-brand-50); color: var(--jc-brand); }
.op-ic.active { color: var(--jc-warn); }
.op-ic.danger:hover { background: var(--jc-down-bg); color: var(--jc-down); }
.mem-content {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--jc-ink);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mem-foot {
  margin-top: 6px;
  font-size: 11px;
  color: var(--jc-ink-3);
}
.md-empty {
  text-align: center;
  padding: 40px 16px;
  color: var(--jc-ink-3);
}
.md-empty p { margin: 0 0 6px; font-size: 14px; color: var(--jc-ink-2); }
.md-empty small { font-size: 12px; line-height: 1.6; }

.md-ft {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 10px;
  border-top: 1px solid var(--jc-line-2);
}
</style>
