<template>
  <div class="jc-page">
    <PageHeader class="notice-header" eyebrow="个人" title="消息通知" desc="查看运营任务、回款跟进、进展反馈、晨报和提醒。">
      <el-switch v-model="unreadOnly" active-text="只看未读" @change="load(1)" />
      <el-button @click="readAll">全部标为已读</el-button>
    </PageHeader>
    <Panel :padding="false" :loading="loading">
      <template v-if="mobile">
        <ul v-if="rows.length" class="notice-list">
          <li v-for="row in rows" :key="row.id">
            <button v-record-delete="notificationRemoval(row)" data-audit-private type="button" class="notice"
                    :class="{ unread: !row.read }" @click="open(row)">
              <span class="notice-meta">
                <StatusPill v-if="row.type" :text="TYPES[row.type] || row.type" :tone="TONE[row.type]" />
                <time :datetime="row.created_at">{{ datetime(row.created_at) }}</time>
              </span>
              <b><i v-if="!row.read" class="jc-dot down" role="img" aria-label="未读" />{{ row.title }}</b>
              <span v-if="row.content" class="notice-content">{{ row.content }}</span>
            </button>
          </li>
        </ul>
        <div v-else class="notice-empty jc-muted" role="status">{{ loading ? '加载中…' : unreadOnly ? '暂无未读消息' : '暂无消息' }}</div>
      </template>
      <el-table v-else :data="rows" @row-click="open" @row-contextmenu="notificationMenu">
        <el-table-column width="36"><template #default="{ row }"><i v-if="!row.read" class="jc-dot down" /></template></el-table-column>
        <el-table-column label="标题" min-width="260"><template #default="{ row }"><b :class="{ 'jc-muted': row.read }">{{ row.title }}</b></template></el-table-column>
        <el-table-column label="内容" min-width="420"><template #default="{ row }"><span class="jc-muted" style="white-space:pre-line">{{ row.content }}</span></template></el-table-column>
        <el-table-column label="类型" width="110"><template #default="{ row }"><StatusPill :text="TYPES[row.type] || row.type" :tone="TONE[row.type]" /></template></el-table-column>
        <el-table-column label="时间" width="160"><template #default="{ row }">{{ datetime(row.created_at) }}</template></el-table-column>
      </el-table>
    </Panel>
    <el-pagination v-model:current-page="page" :layout="mobile ? 'prev, slot, next' : 'total, prev, pager, next'"
                   :hide-on-single-page="mobile" :total="total" :page-size="pageSize" @current-change="changePage">
      <span aria-live="polite">第 {{ page }} / {{ Math.ceil(total / pageSize) }} 页</span>
    </el-pagination>
  </div>
</template>

<script setup>
import { recordRemoval, rowDeletion } from '@/composables/useRecordDeletion'
import { useMediaQuery } from '@/composables/useMediaQuery'
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import api from '@/api/client'
import { datetime } from '@/utils/format'

const TYPES = { kb_share: '跨部门资料', morning_report: '晨报', daily_expense: '每日支出', reminder: '催交提醒', alert: '预警', overdue: '延期', job_failed: '任务告警', approval: '审批登记', report: '报表', operations_project_assignment: '运营项目', operations_task: '运营任务', operations_assignment: '运营任务', operations_reminder: '待办提醒', workbook_collection_request: '回款跟进', workbook_collection_reply: '跟进回复', workbook_collection_progress: '跟进进展' }
const TONE = { alert: 'warn', overdue: 'down', job_failed: 'down', morning_report: 'brand', approval: 'up', operations_task: 'brand', operations_reminder: 'warn', workbook_collection_request: 'warn', workbook_collection_reply: 'up', workbook_collection_progress: 'up' }
const router = useRouter()
const mobile = useMediaQuery('(max-width: 560px)')
const pageSize = 20
Object.assign(TYPES, { hr_vehicle_alert: '车辆提醒', workbook_payment_due: '到期未收', workbook_collection_overdue: '回款反馈超时', workbook_collection_followup: '回款跟进', record_followup: '业务跟进', key_project_assignment: '重点项目' })
Object.assign(TONE, { kb_share: 'brand', hr_vehicle_alert: 'warn', workbook_payment_due: 'warn', workbook_collection_overdue: 'warn', workbook_collection_followup: 'warn', key_project_assignment: 'brand' })
const rows = ref([]); const total = ref(0); const page = ref(1); const loading = ref(false); const unreadOnly = ref(false)
async function load(p = page.value) {
  page.value = p; loading.value = true
  try { const r = await api.get('/notifications', { page: p, page_size: pageSize, unread: unreadOnly.value }); rows.value = r.items; total.value = r.total }
  finally { loading.value = false }
}
async function changePage(p) {
  await load(p)
  if (mobile.value) window.scrollTo(0, 0)
}
async function readAll() { await api.post('/notifications/read', {}); load() }
async function open(row) {
  if (!row.read) await api.post('/notifications/read', { ids: [row.id] })
  if (row.link) router.push(row.link); else load()
}
onMounted(load)

const notificationRemoval = row => recordRemoval('notification', row.id, row.title, () => load(), { title: '删除消息' })
const notificationMenu = rowDeletion(notificationRemoval)
</script>

<style scoped>
.notice-list { margin: 0; padding: 0; list-style: none; }
.notice-list li + li { border-top: 1px solid var(--jc-line-2); }
.notice {
  display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; width: 100%;
  padding: 14px; border: 0; background: none; text-align: left; cursor: pointer;
  font: inherit; line-height: 1.55; color: var(--jc-ink-2); overflow-wrap: anywhere;
}
.notice:active { background: var(--jc-brand-50); }
.notice-meta { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.notice-meta .jc-pill { white-space: normal; height: auto; max-width: 100%; }
.notice-meta time { margin-left: auto; color: var(--jc-ink-3); font-size: 12px; }
.notice b { font-size: 15px; font-weight: 500; }
.notice.unread b { color: var(--jc-ink); font-weight: 600; }
.notice-content { white-space: pre-line; }
.notice-empty { text-align: center; padding: 36px 12px; }
@media (max-width: 560px) {
  .notice-header :deep(.r) { width: 100%; justify-content: space-between; }
  .notice-header .el-button, .notice-header .el-switch { min-height: 44px; }
  .el-pagination { justify-content: center; gap: 12px; }
  .el-pagination :deep(button) { min-width: 44px; height: 44px; }
}
</style>
