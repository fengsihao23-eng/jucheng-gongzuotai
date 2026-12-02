<template>
  <el-dialog v-model="open" title="归档总汇" width="min(1040px, calc(100vw - 24px))"
    append-to-body destroy-on-close>
    <div v-loading="loading" class="archive-summary">
      <div v-if="result" class="jc-row wrap archive-filters" role="group" aria-label="归档分类">
        <el-button v-for="[value, label] in categories" :key="value" :type="category === value ? 'primary' : 'default'"
          :aria-pressed="category === value" @click="choose(value)">{{ label }}（{{ count(value) }}）</el-button>
      </div>
      <el-alert v-if="error" :title="error" type="warning" :closable="false" show-icon>
        <el-button link type="primary" @click="load()">重试</el-button>
      </el-alert>
      <el-table v-else-if="result" :data="result.items" row-key="id" empty-text="暂无归档记录">
        <el-table-column :label="view === 'tender' ? '项目名称' : '工单主题'" prop="name" min-width="185" show-overflow-tooltip />
        <el-table-column v-if="view === 'tender'" label="项目分类" width="96">
          <template #default="{ row }">{{ row.profile === 'tender' ? '招标项目' : '在建项目' }}</template>
        </el-table-column>
        <el-table-column label="归档分类" width="115">
          <template #default="{ row }"><StatusPill :text="ARCHIVE_CATEGORIES[row.archive_category]" tone="info" /></template>
        </el-table-column>
        <el-table-column label="归档时间" width="140">
          <template #default="{ row }"><span class="jc-num">{{ datetime(row.archived_at) }}</span></template>
        </el-table-column>
        <LatestFollowupColumns :content-label="view === 'tender' ? '最新跟进进度' : '最新跟进情况'" />
        <el-table-column label="操作" width="98" fixed="right">
          <template #default="{ row }">
            <el-button link type="primary" aria-haspopup="dialog" @click="showFeedback(row)">跟踪反馈</el-button>
          </template>
        </el-table-column>
      </el-table>
      <el-pagination v-if="!error && result && result.total > result.size" class="archive-pagination"
        :current-page="result.page" :total="result.total" :page-size="result.size" :pager-count="5"
        layout="total, prev, pager, next" @current-change="load" />
    </div>
  </el-dialog>
  <WorkbookFeedbackDialog ref="feedbackDialog" />
</template>

<script setup>
import { ref, watch } from 'vue'
import api from '@/api/client'
import LatestFollowupColumns from '@/components/records/LatestFollowupColumns.vue'
import WorkbookFeedbackDialog from '@/components/WorkbookFeedbackDialog.vue'
import { useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime } from '@/utils/format'
import { ARCHIVE_CATEGORIES } from '@/utils/workbookArchive'

const props = defineProps({ view: { type: String, required: true } })
const open = defineModel({ type: Boolean, required: true })
const result = ref(null), loading = ref(false), error = ref(''), category = ref('')
const feedbackDialog = ref(null)
const categories = [['', '全部归档'], ...Object.entries(ARCHIVE_CATEGORIES)]
let request = 0

function count(value) {
  const counts = result.value.counts
  return value ? counts[value] || 0 : Object.values(counts).reduce((total, current) => total + current, 0)
}

async function load(page = result.value?.page || 1, quiet = false) {
  const id = ++request
  if (!quiet) loading.value = true
  try {
    const data = await api.get(`/business-workbook/${props.view}/archives`, { category: category.value || undefined, page }, { silent: true })
    if (id === request) {
      result.value = data
      error.value = ''
    }
  } catch (err) {
    if (id === request && (!quiet || [40301, 40401].includes(err.code))) error.value = err.message || '读取归档失败，请重试。'
  } finally {
    if (id === request) loading.value = false
  }
}

function choose(value) {
  if (value === category.value && !error.value) return
  category.value = value
  load(1)
}

function showFeedback(row) {
  feedbackDialog.value.show({ kind: `workbook-${props.view}`, id: row.row, sheet: row.sheet_id, revision: result.value.revision }, row.name)
}

watch(open, active => {
  if (active) {
    category.value = ''
    result.value = null
    error.value = ''
    load(1)
  } else {
    request++
  }
})
useBusinessRefresh(() => load(result.value?.page, true), { enabled: () => open.value && !loading.value })
</script>

<style scoped>
.archive-summary { min-height: 90px; }
.archive-filters { gap: 8px; margin-bottom: 12px; }
.archive-filters .el-button { margin-left: 0; }
.archive-pagination { justify-content: flex-end; margin-top: 14px; }
</style>
