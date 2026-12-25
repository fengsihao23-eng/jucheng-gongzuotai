<template>
  <div class="jc-page sporadic-page">
    <el-button link @click="router.push('/collections')">← 回款情况</el-button>
    <PageHeader eyebrow="回款情况" title="零星回款" desc="汇总企微「小额零星回款」列，同一合同与回款情况共用跟进记录。">
      <el-button @click="emit('manual')">手工跟进</el-button>
      <el-button v-if="source?.can_sync" :loading="syncing" @click="syncNow">检查表格更新</el-button>
      <el-button :loading="loading" @click="load()">刷新页面</el-button>
    </PageHeader>

    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false">
      <el-button link type="primary" @click="load()">重试</el-button>
    </el-alert>
    <template v-else-if="data?.active">
      <div class="overview mb-16">
        <Kpi :label="keyword || sheet ? '筛选合计' : '小额零星回款合计'" :value="amountText(data.amount)" unit="元"
          :hint="data.amount == null ? '来源待核对' : `共有 ${data.total} 笔原表金额`" />
        <section class="jc-card sync-status" aria-label="企微同步状态">
          <div class="jc-row wrap"><strong>{{ source.title }}</strong><span>版本 {{ source.revision }}</span>
            <StatusPill :text="syncStatus" :tone="source.stale ? 'warn' : 'up'" />
          </div>
          <p class="jc-small jc-muted">最近检查 {{ datetime(source.checked_at) }} · 最近更新 {{ datetime(source.synced_at) }}
            · 每 {{ source.poll_minutes / 60 }} 小时检查</p>
          <el-alert v-if="source.stale" :title="syncWarning" type="warning" show-icon :closable="false">
            <WecomAuthorizationAction v-if="source.can_sync && source.authorization_required" :source="source"
              urgent show-retry :loading="syncing" @retry="syncNow" />
          </el-alert>
        </section>
      </div>
      <el-alert v-for="warning in data.warnings" :key="warning" :title="warning" type="warning"
        show-icon :closable="false" class="mb-8" />

      <Panel title="小额零星回款明细" :loading="loading" :padding="false">
        <template #extra>
          <form class="filters" @submit.prevent="search">
            <el-select v-model="sheet" aria-label="零星回款来源" class="source-filter" :empty-values="[null, undefined]" @change="search">
              <el-option label="两张表合并" value="" />
              <el-option v-for="item in data.sheets" :key="item.id" :label="item.name" :value="item.id" />
            </el-select>
            <el-input v-model="draftKeyword" clearable maxlength="100" aria-label="搜索零星回款项目"
              placeholder="合同名称 / 客户 / 负责人" @clear="search" />
            <el-button native-type="submit">搜索</el-button>
          </form>
        </template>
        <el-table :data="data.items" row-key="id" empty-text="暂无符合条件的小额零星回款">
          <el-table-column label="合同名称 / 客户" min-width="195">
            <template #default="{ row }">
              <CollectionContractName v-if="row.feedback_row" :name="row.name" @open="showFeedback(row)" />
              <span v-else>{{ row.name }}</span>
              <div v-if="row.customer" class="jc-small jc-muted jc-ellipsis">{{ row.customer }}</div>
            </template>
          </el-table-column>
          <el-table-column label="小额零星回款（元）" width="150" align="right">
            <template #default="{ row }"><span class="jc-num">{{ amountText(row.amount) }}</span></template>
          </el-table-column>
          <el-table-column prop="owner_name" label="负责人" min-width="85">
            <template #default="{ row }">{{ row.owner_name || '—' }}</template>
          </el-table-column>
          <el-table-column label="来源 / 单元格" min-width="215" :show-overflow-tooltip="{ effect: 'light' }">
            <template #default="{ row }">
              <div>{{ row.sheet_name }}</div><span class="jc-small jc-muted">{{ row.cell }}</span>
            </template>
          </el-table-column>
          <LatestFollowupColumns :preview="false" />
          <el-table-column label="操作" width="112" fixed="right">
            <template #default="{ row }">
              <div v-if="row.feedback_row" class="sporadic-actions">
                <el-button link type="primary" aria-haspopup="dialog" @click="showFeedback(row)">跟踪反馈</el-button>
                <router-link :to="executionLink(row)">执行情况</router-link>
              </div>
              <span v-else class="jc-muted" title="原表项目标识待核对">—</span>
            </template>
          </el-table-column>
        </el-table>
        <el-pagination v-if="data.total > data.size" class="pagination" :current-page="data.page"
          :total="data.total" :page-size="data.size" layout="total, prev, pager, next"
          :pager-count="5" @current-change="changePage" />
      </Panel>
    </template>
    <el-skeleton v-else :rows="6" animated />

    <RecordDetailDialog v-if="target" v-model="feedbackOpen" :target="target" @closed="target = null"
      dialog-title="跟踪反馈" progress-hint="填写跟进情况，同步显示在该合同的回款记录中。" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import CollectionContractName from '@/components/CollectionContractName.vue'
import LatestFollowupColumns from '@/components/records/LatestFollowupColumns.vue'
import RecordDetailDialog from '@/components/records/RecordDetailDialog.vue'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime } from '@/utils/format'

const emit = defineEmits(['manual', 'unconfigured'])
const router = useRouter()
const data = ref(null), page = ref(1), sheet = ref(''), keyword = ref(''), draftKeyword = ref('')
const error = ref(''), loading = ref(false), syncing = ref(false)
const target = ref(null), feedbackOpen = ref(false)
const source = computed(() => data.value?.source)
const syncStatus = computed(() => {
  if (source.value.authorization_required) return '授权待续期'
  if (!source.value.enabled) return '同步已暂停'
  return source.value.stale ? '需检查同步' : '自动同步中'
})
const syncWarning = computed(() => source.value.authorization_required
  ? '企微文档授权已过期，当前显示最近一次成功同步的数据。'
  : source.value.last_error || '当前显示最近一次成功同步的数据。')
let version = 0

function amountText(value) {
  if (value == null) return '—'
  const [whole, fraction = ''] = value.split('.')
  return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${fraction.padEnd(2, '0')}`
}

async function load(quiet = false) {
  const current = ++version
  if (!quiet) loading.value = true
  try {
    const result = await api.get('/business-workbook/collections/sporadic',
      { sheet: sheet.value, keyword: keyword.value, page: page.value }, { silent: true })
    if (current !== version) return
    if (!result.active) return emit('unconfigured')
    data.value = result
    page.value = result.page
    error.value = ''
  } catch (err) {
    if (current === version && sheet.value && err.code === 40401) {
      sheet.value = ''
      page.value = 1
      return load()
    }
    if (current === version && (!quiet || !data.value || [40101, 40301].includes(err.code))) {
      error.value = err.message || '读取企微零星回款失败，请重试。'
    }
  } finally {
    if (current === version) loading.value = false
  }
}

function changePage(value) {
  page.value = value
  load()
}
function search() {
  keyword.value = draftKeyword.value.trim()
  changePage(1)
}
function showFeedback(row) {
  target.value = { kind: 'workbook-sporadic', id: row.feedback_row, sheet: row.sheet_id, revision: source.value.revision }
  feedbackOpen.value = true
}
function executionLink(row) {
  return { name: 'collection-execution', params: { sheet: row.sheet_id, row: row.feedback_row },
    query: { revision: source.value.revision, back: router.currentRoute.value.fullPath } }
}
async function syncNow() {
  syncing.value = true
  try {
    const result = await api.post('/business-workbook/sync?view=collections', {}, { timeout: 240000 })
    ElMessage.success(result.changed ? '表格已同步' : '已是企微最新版本')
  } catch { /* API displays the sync error. */ }
  finally { syncing.value = false; await load() }
}

load()
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => !loading.value && !syncing.value })
onBeforeUnmount(() => { version++ })
</script>

<style scoped>
.overview { display: grid; grid-template-columns: minmax(220px, 1fr) minmax(0, 2fr); gap: 14px; }
.sync-status { padding: 14px 18px; }
.sync-status p { margin: 8px 0 0; }
.sync-status :deep(.el-alert) { margin-top: 10px; }
.filters { display: flex; flex-wrap: wrap; gap: 8px; }
.sporadic-actions { display: grid; justify-items: start; gap: 2px; }
.filters .el-input, .source-filter { width: 210px; max-width: 100%; }
.pagination { padding: 12px 16px; }
@media (max-width: 690px) {
  .overview { grid-template-columns: minmax(0, 1fr); }
  .sporadic-page :deep(.panel .hd) { flex-wrap: wrap; }
  .sporadic-page :deep(.el-table-fixed-column--right) { position: static !important; }
}
</style>
