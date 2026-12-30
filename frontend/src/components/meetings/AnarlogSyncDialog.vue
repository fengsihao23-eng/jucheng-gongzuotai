<template>
  <el-dialog
    :model-value="modelValue"
    title="Anarlog 本地会议同步中心"
    width="min(820px, 95vw)"
    destroy-on-close
    @update:model-value="$emit('update:modelValue', $event)"
  >
    <div class="an-shell">
      <!-- 顶部状态条 -->
      <div class="an-banner">
        <div class="an-banner-left">
          <span class="jc-dot" :class="status.local_available ? 'up' : 'warn'"></span>
          <div>
            <strong>{{ status.local_available ? '本机 Anarlog 已直连就绪' : '云端模式 · 支持导入或本机脚本一键推送' }}</strong>
            <div class="jc-small jc-muted">{{ status.message || '将 Anarlog 本地记录与完整转写幂等同步进工作台共享会议库' }}</div>
          </div>
        </div>
        <div class="an-stat jc-small">
          已同步 <b>{{ status.synced_count || 0 }}</b> 场
        </div>
      </div>

      <!-- 通用共享配置 -->
      <div class="an-opts">
        <div class="opt-item">
          <span class="jc-small jc-muted">同步后共享范围</span>
          <el-select v-model="visibility" size="small" style="width: 140px">
            <el-option label="全公司" value="company" />
            <el-option label="指定部门" value="department" />
            <el-option label="指定成员" value="selected" />
          </el-select>
        </div>
        <el-select v-if="visibility === 'department'" v-model="departmentIds" multiple filterable size="small" placeholder="选择部门" style="min-width: 200px">
          <el-option v-for="d in departments" :key="d.id" :value="d.id" :label="d.name" />
        </el-select>
        <el-select v-if="visibility === 'selected'" v-model="memberIds" multiple filterable size="small" placeholder="选择成员" style="min-width: 220px">
          <el-option v-for="u in users" :key="u.id" :value="u.id" :label="u.name" />
        </el-select>
        <div class="opt-item">
          <el-switch v-model="autoAnalyze" size="small" />
          <span class="jc-small jc-muted">同步后自动 AI 整理与生成白板</span>
        </div>
      </div>

      <el-tabs v-model="tab">
        <!-- Tab 1: 本机直连 -->
        <el-tab-pane label="本机直连一键同步" name="local">
          <div class="local-bar">
            <el-input v-model="searchQ" size="small" clearable placeholder="搜索本机 Anarlog 会议标题…" @keyup.enter="loadLocal" />
            <el-button size="small" :loading="loadingLocal" @click="loadLocal">扫描本机</el-button>
            <el-button size="small" type="primary" :loading="syncing" :disabled="!status.local_available || !localItems.length" @click="syncSelectedLocal">
              {{ selectedIds.length ? `一键同步已选 (${selectedIds.length})` : '一键同步全部本机会议' }}
            </el-button>
          </div>
          <el-alert
            v-if="!status.local_available"
            type="info"
            :closable="false"
            title="当前访问的是云端工作台服务器，无法直接读取你个人电脑上的本地数据库。"
            description="请切换到右侧「本机 CLI 一键云同步」复制一行命令在电脑终端执行，或使用「文件 / JSON 导入」上传 Anarlog 导出的会议记录。"
            style="margin-bottom: 12px"
          />
          <el-table
            v-else
            :data="localItems"
            v-loading="loadingLocal"
            max-height="320"
            @selection-change="rows => selectedIds = rows.map(r => r.anarlog_id)"
          >
            <el-table-column type="selection" width="44" />
            <el-table-column label="会议标题" prop="title" min-width="200" show-overflow-tooltip />
            <el-table-column label="时间" width="160">
              <template #default="{ row }">{{ row.started_at ? new Date(row.started_at).toLocaleString('zh-CN') : '-' }}</template>
            </el-table-column>
            <el-table-column label="状态" width="100">
              <template #default="{ row }">
                <el-tag size="small" :type="row.synced ? 'success' : 'info'">{{ row.synced ? '已同步' : '未同步' }}</el-tag>
              </template>
            </el-table-column>
          </el-table>
        </el-tab-pane>

        <!-- Tab 2: 文件 / JSON 导入 -->
        <el-tab-pane label="文件 / JSON 导入" name="file">
          <div class="import-grid">
            <div class="file-box">
              <input ref="impFileInput" type="file" accept=".json,.md,.txt" class="hidden-file" @change="onPickFile" />
              <div class="file-trigger" @click="impFileInput?.click()">
                <strong>{{ pickedFile ? pickedFile.name : '点击选择 Anarlog 导出的 .json / .md / .txt 文件' }}</strong>
                <span class="jc-small jc-muted">自动识别标题、摘要、行动项与完整转写，并幂等去重入库</span>
              </div>
              <el-button v-if="pickedFile" type="primary" :loading="syncing" @click="submitFileImport">上传并同步进共享库</el-button>
            </div>
            <div>
              <div class="jc-small jc-muted mb-8">或者直接粘贴 `anarlog --json meetings get &lt;id&gt;` 输出 JSON：</div>
              <el-input v-model="rawJson" type="textarea" :rows="6" placeholder='{"id":"...", "title":"客户方案会", "summary":"...", "transcript":"..."}' />
              <div style="margin-top: 10px; display: flex; justify-content: flex-end">
                <el-button type="primary" :loading="syncing" :disabled="!rawJson.trim()" @click="submitJsonImport">解析并同步进共享库</el-button>
              </div>
            </div>
          </div>
        </el-tab-pane>

        <!-- Tab 3: 本机 CLI 一键推送到云端 -->
        <el-tab-pane label="本机 CLI 一键云同步" name="cli">
          <div class="cli-card">
            <p class="jc-small" style="margin: 0; line-height: 1.7">
              适用于在任何安装了 Anarlog 桌面端 / CLI 的电脑（Mac / Linux / Windows）上，把本机会议及分页转写一键增量推送到当前工作台云端共享会议库（<b>{{ originUrl }}</b>）。
            </p>
            <div class="cli-step">
              <div class="step-hd">
                <span>1. 下载本机零依赖同步脚本（仅需 Python 3）</span>
                <el-button size="small" type="primary" plain @click="downloadScript">下载 sync_anarlog_to_cloud.py</el-button>
              </div>
            </div>
            <div class="cli-step">
              <div class="step-hd">
                <span>2. 在电脑终端执行一键同步（已自动填入当前工作台地址与登录令牌）</span>
                <el-button size="small" @click="copyCmd">复制命令</el-button>
              </div>
              <pre class="cli-code">{{ syncCommand }}</pre>
              <div class="jc-small jc-muted">重复执行会自动按 Anarlog 会议 ID 幂等去重更新，不会产生重复记录。</div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>
  </el-dialog>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import api, { getToken } from '@/api/client'

const props = defineProps({
  modelValue: Boolean,
  departments: { type: Array, default: () => [] },
  users: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue', 'synced'])

const tab = ref('local')
const status = ref({ local_available: false, synced_count: 0, message: '' })
const localItems = ref([])
const loadingLocal = ref(false)
const syncing = ref(false)
const searchQ = ref('')
const selectedIds = ref([])
const visibility = ref('company')
const departmentIds = ref([])
const memberIds = ref([])
const autoAnalyze = ref(false)
const pickedFile = ref(null)
const impFileInput = ref(null)
const rawJson = ref('')

const originUrl = computed(() => window.location.origin)
const syncCommand = computed(() => {
  const token = getToken() || '<你的工作台Token>'
  const extra = autoAnalyze.value ? ' --auto-analyze' : ''
  return `python3 sync_anarlog_to_cloud.py --server "${originUrl.value}" --token "${token}" --visibility ${visibility.value} --limit 20${extra}`
})

async function loadStatus() {
  try {
    status.value = await api.get('/meetings/anarlog/status', {}, { silent: true })
    if (status.value.local_available) {
      tab.value = 'local'
      await loadLocal()
    } else {
      tab.value = 'cli'
    }
  } catch {
    tab.value = 'cli'
  }
}

async function loadLocal() {
  loadingLocal.value = true
  try {
    const res = await api.get('/meetings/anarlog/local', { q: searchQ.value, limit: 50 })
    localItems.value = res.items || []
  } finally {
    loadingLocal.value = false
  }
}

async function syncSelectedLocal() {
  syncing.value = true
  try {
    const res = await api.post('/meetings/anarlog/sync-local', {
      meeting_ids: selectedIds.value,
      visibility: visibility.value,
      department_ids: departmentIds.value,
      member_ids: memberIds.value,
      auto_analyze: autoAnalyze.value,
    })
    ElMessage.success(res.message || '同步成功')
    await loadStatus()
    emit('synced', res.items || [])
  } finally {
    syncing.value = false
  }
}

function onPickFile(e) {
  pickedFile.value = e.target.files?.[0] || null
}

async function submitFileImport() {
  if (!pickedFile.value) return
  syncing.value = true
  try {
    const res = await api.upload('/meetings/anarlog/import-file', pickedFile.value, {
      visibility: visibility.value,
      auto_analyze: String(autoAnalyze.value),
    })
    ElMessage.success(res.message || '文件已同步进共享会议库')
    pickedFile.value = null
    await loadStatus()
    emit('synced', res.items || [])
    emit('update:modelValue', false)
  } finally {
    syncing.value = false
  }
}

async function submitJsonImport() {
  let parsed
  try {
    parsed = JSON.parse(rawJson.value)
  } catch {
    ElMessage.error('JSON 格式不正确，请检查粘贴内容')
    return
  }
  syncing.value = true
  try {
    const res = await api.post('/meetings/anarlog/import', {
      meetings: parsed,
      visibility: visibility.value,
      department_ids: departmentIds.value,
      member_ids: memberIds.value,
      auto_analyze: autoAnalyze.value,
    })
    ElMessage.success(res.message || '同步成功')
    rawJson.value = ''
    await loadStatus()
    emit('synced', res.items || [])
    emit('update:modelValue', false)
  } finally {
    syncing.value = false
  }
}

function downloadScript() {
  api.download('/meetings/anarlog/sync-script', {}, 'sync_anarlog_to_cloud.py')
}

async function copyCmd() {
  try {
    await navigator.clipboard.writeText(syncCommand.value)
    ElMessage.success('同步命令已复制到剪贴板')
  } catch {
    ElMessage.info('请手动选中命令复制')
  }
}

watch(() => props.modelValue, (open) => {
  if (open) loadStatus()
})
</script>

<style scoped>
.an-shell { display: grid; gap: 14px; }
.an-banner {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 14px; border-radius: 10px; background: var(--jc-surface-2); border: 1px solid var(--jc-line);
}
.an-banner-left { display: flex; align-items: center; gap: 10px; }
.an-stat { background: var(--jc-brand-50); color: var(--jc-brand); padding: 4px 12px; border-radius: 999px; white-space: nowrap; }
.an-opts { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; padding: 10px 12px; background: #fff; border: 1px solid var(--jc-line-2); border-radius: 8px; }
.opt-item { display: flex; align-items: center; gap: 8px; }
.local-bar { display: flex; gap: 8px; margin-bottom: 12px; }
.import-grid { display: grid; gap: 14px; }
.file-box { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 16px; border: 1.5px dashed var(--jc-line); border-radius: 10px; background: var(--jc-surface-2); }
.file-trigger { display: grid; gap: 4px; cursor: pointer; flex: 1; }
.hidden-file { display: none; }
.cli-card { display: grid; gap: 14px; }
.cli-step { padding: 14px; border: 1px solid var(--jc-line); border-radius: 10px; background: var(--jc-surface-2); display: grid; gap: 10px; }
.step-hd { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-weight: 500; font-size: 13px; }
.cli-code {
  margin: 0; padding: 12px; border-radius: 8px; background: #1d1f24; color: #f6f4ef;
  font-size: 12px; line-height: 1.6; overflow-x: auto; white-space: pre-wrap; word-break: break-all;
}
</style>
