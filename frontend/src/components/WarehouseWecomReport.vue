<template>
  <section v-loading="loading" class="wecom-warehouse" aria-label="企业微信仓库报表">
    <header class="warehouse-header">
      <div class="warehouse-heading"><span class="warehouse-icon"><el-icon><Box /></el-icon></span>
        <div><h3>{{ monthLabel ? monthLabel + '库存' : '企微库存报表' }}</h3><p>{{ source?.title || '综合部月度报表共享库 · 仓库报表' }}</p></div>
      </div>
      <div class="warehouse-actions">
        <span v-if="source?.synced_at" class="jc-small jc-muted">更新于 {{ datetime(source.synced_at) }} · 每 2 小时检查</span>
        <el-button v-if="source?.can_sync" :icon="Refresh" :loading="syncing" @click="sync">检查库存更新</el-button>
      </div>
    </header>
    <el-alert v-if="error || source?.last_error" :title="error || source.last_error" :closable="false" type="warning" show-icon>
      <WecomAuthorizationAction v-if="source?.authorization_url" :source="source" :loading="syncing" show-retry @retry="sync" />
    </el-alert>
    <el-empty v-if="!reports.length && !loading" :description="source?.mapped === false ? '该项目暂未找到对应的仓库报表' : '等待企微库存首次同步'" :image-size="66" />
    <template v-if="sheet && group">
      <div class="warehouse-controls">
        <el-radio-group v-model="sheetName" aria-label="仓库报表类型">
          <el-radio-button v-for="item in reports" :key="item.name" :value="item.name">{{ item.name }}</el-radio-button>
        </el-radio-group>
        <el-select v-if="sheet.groups.length > 1" v-model="groupName" aria-label="选择原表仓库" class="warehouse-select">
          <el-option v-for="item in sheet.groups" :key="item.name" :value="item.name" :label="item.name" />
        </el-select>
        <el-input v-model="query" aria-label="搜索物料" placeholder="搜索商品、型号或备注" clearable class="warehouse-search"><template #prefix><el-icon><Search /></el-icon></template></el-input>
      </div>
      <p v-if="sheet.groups.length === 1 && group.name" class="warehouse-group">{{ group.name }}</p>
      <div v-if="group.totals" class="warehouse-totals jc-grid c4">
        <div v-for="(label, index) in group.columns" :key="label" class="stock-tile" :class="{ featured: group.stock === index }">
          <span>{{ label }}</span><b class="jc-num">{{ rawNumber(group.totals[index]) }}</b>
          <small>原表合计</small>
        </div>
      </div>
      <div class="warehouse-list">
        <header><strong>{{ sheet.name }}</strong><span class="jc-small jc-muted">{{ visibleRows.length }} 项<span v-if="query"> · 共 {{ group.rows.length }} 项</span></span></header>
        <el-table :data="displayRows" row-key="key" empty-text="没有符合条件的物料" stripe>
          <el-table-column v-for="(label, index) in sheet.fields" :key="label" :label="label"
                           :min-width="fieldWidth(label)" show-overflow-tooltip>
            <template #default="{ row }"><strong v-if="label === '商品名称'">{{ row.cells[index] }}</strong><span v-else>{{ row.cells[index] ?? '—' }}</span></template>
          </el-table-column>
          <el-table-column v-for="(label, index) in group.columns" :key="label" :label="label"
                           min-width="112" align="right" :class-name="index === group.stock ? 'stock-value' : ''">
            <template v-if="group.parents" #header><span class="flow-heading"><small>{{ group.parents[index] }}</small>{{ label }}</span></template>
            <template #default="{ row }"><span class="jc-num">{{ rawNumber(row.cells[sheet.fields.length + index]) }}</span></template>
          </el-table-column>
        </el-table>
        <el-pagination v-if="visibleRows.length > pageSize" v-model:current-page="page" :page-size="pageSize"
                       :total="visibleRows.length" layout="prev, pager, next" />
      </div>
      <p v-for="note in sheet.notes" :key="note" class="jc-small jc-muted source-note">{{ note }}</p>
    </template>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Box, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { AUTO_REFRESH_MS, announceBusinessChange, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime } from '@/utils/format'

const props = defineProps({ projectId: Number, active: Boolean })
const data = ref(null), loading = ref(false), syncing = ref(false), error = ref('')
const sheetName = ref(''), groupName = ref(''), query = ref(''), page = ref(1)
const pageSize = 15
const source = computed(() => data.value?.source)
const reports = computed(() => data.value?.reports || [])
const sheet = computed(() => reports.value.find(item => item.name === sheetName.value) || reports.value[0])
const group = computed(() => sheet.value?.groups.find(item => item.name === groupName.value) || sheet.value?.groups[0])
const monthLabel = computed(() => source.value?.period?.replace(/-(\d\d)$/, (_, month) => ' 年 ' + Number(month) + ' 月') || '')
const visibleRows = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  return (group.value?.rows || []).map((cells, key) => ({ cells, key }))
    .filter(row => !term || row.cells.some(cell => String(cell ?? '').toLocaleLowerCase().includes(term)))
})
const displayRows = computed(() => visibleRows.value.slice((page.value - 1) * pageSize, page.value * pageSize))
watch(sheet, current => {
  if (current && !current.groups.some(item => item.name === groupName.value)) groupName.value = current.groups[0]?.name || ''
})
watch(reports, current => {
  if (!current.some(item => item.name === sheetName.value)) sheetName.value = current[0]?.name || ''
})
watch([sheetName, groupName, query], () => { page.value = 1 })
watch(visibleRows, rows => { page.value = Math.min(page.value, Math.max(1, Math.ceil(rows.length / pageSize))) })

function rawNumber(value) {
  if (value == null) return '—'
  const [integer, fraction] = String(value).split('.')
  return integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (fraction ? '.' + fraction : '')
}
const fieldWidth = label => ({ 序号: 60, 商品名称: 208, 规格型号: 154, 单位: 62, 商品明细备注: 204 })[label] || 110
const endpoint = computed(() => '/operations/' + props.projectId + '/warehouse/wecom-report')
let request = 0
async function load(quiet = false) {
  if (!props.active) return
  const id = ++request
  if (!quiet) loading.value = true
  try {
    const result = await api.get(endpoint.value, undefined, { silent: true })
    if (id === request) { data.value = result; error.value = '' }
  } catch (err) {
    if (id === request) error.value = err.message || '暂时无法读取企微库存报表'
  } finally { if (id === request) loading.value = false }
}
async function sync() {
  if (syncing.value) return
  syncing.value = true
  try {
    const result = await api.post(endpoint.value + '/sync', {}, { timeout: 240000 })
    ElMessage.success(result.message)
    announceBusinessChange()
  } catch { /* API client displays the error. */ }
  finally { await load(); syncing.value = false }
}
watch(() => [props.projectId, props.active], () => load(), { immediate: true })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active && !syncing.value && !loading.value })
</script>

<style scoped>
.wecom-warehouse { display: grid; gap: 15px; min-width: 0; }
.warehouse-header, .warehouse-actions, .warehouse-controls, .warehouse-heading { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.warehouse-header { justify-content: space-between; padding: 15px 16px; border: 1px solid var(--jc-brand-100); border-radius: 9px; background: var(--jc-brand-50); }
.warehouse-heading h3 { margin: 0; font-size: 20px; }
.warehouse-heading p { margin: 4px 0 0; font-size: 12px; color: var(--jc-ink-2); overflow-wrap: anywhere; }
.warehouse-icon { display: grid; place-items: center; border-radius: 10px; width: 39px; height: 39px; background: var(--jc-surface); font-size: 21px; color: var(--jc-brand); }
.warehouse-group { margin: -3px 0; color: var(--jc-ink-2); font-size: 13px; font-weight: 600; }
.warehouse-select { width: min(245px, 100%); }.warehouse-search { width: min(270px, 100%); }
.warehouse-totals { gap: 12px; }
.stock-tile { display: grid; gap: 7px; padding: 14px 16px; border: 1px solid var(--jc-line); border-radius: 9px; background: var(--jc-surface); }
.stock-tile.featured { border-color: #c3dace; background: #f5faf7; color: var(--jc-up); }
.stock-tile span { font-weight: 600; font-size: 13px; }.stock-tile b { font-size: clamp(21px, 3vw, 31px); font-weight: 700; }
.stock-tile small { color: var(--jc-ink-3); }
.warehouse-list { border: 1px solid var(--jc-line); border-radius: 9px; min-width: 0; overflow: hidden; }
.warehouse-list header { display: flex; align-items: center; gap: 10px; padding: 13px 16px; }.warehouse-list .el-pagination { margin: 8px 12px; }
.warehouse-list :deep(td.stock-value) { color: var(--jc-up); font-weight: 650; background: #f7faf8; }
.flow-heading { display: grid; }.flow-heading small { color: var(--jc-brand); font-size: 11px; }.source-note { margin: 0; }
@media (max-width: 720px) { .warehouse-totals { grid-template-columns: repeat(2, minmax(0, 1fr)); }.warehouse-totals .stock-tile { padding: 10px; } }
</style>
