<template>
  <section class="jc-card engineer-task-details" aria-labelledby="engineer-detail-title">
    <header class="detail-header">
      <div>
        <div class="detail-heading">
          <h2 id="engineer-detail-title" tabindex="-1">任务明细</h2>
          <span v-if="report" class="result-count">共 <b class="jc-num">{{ report.total }}</b> 项可查看</span>
        </div>
        <p v-if="filter" class="detail-context">{{ monthLabel }} · {{ filter.name }} · {{ filter.label }}</p>
      </div>
      <el-button v-if="filter" link type="primary" @click="emit('clear')">清除筛选</el-button>
    </header>

    <div v-if="report?.restricted_count" class="restricted-note" role="status">
      <el-icon aria-hidden="true"><Lock /></el-icon>
      另有 {{ report.restricted_count }} 项须在原项目授权后查看。
    </div>

    <div v-loading="loading" class="task-results">
      <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" class="error">
        <el-button link type="primary" @click="load()">重试</el-button>
      </el-alert>
      <template v-else-if="report?.items.length">
        <div class="task-columns" aria-hidden="true">
          <span>任务 / 所属项目</span><span>完成状态</span><span>最新反馈</span><span />
        </div>
        <ul class="task-list">
          <li v-for="item in report.items" :key="item.id">
            <RouterLink :to="item.path" class="task-row">
              <span class="task-main">
                <strong>{{ item.title }}</strong>
                <span class="task-meta">
                  <span>{{ item.project }}</span>
                  <span v-if="item.due_on">截止 {{ item.due_on }}</span>
                  <span v-if="item.carryover" class="carryover">跨月结转</span>
                </span>
              </span>
              <StatusPill :text="item.status" :tone="statusTone(item)" dot class="task-status" />
              <span class="task-feedback">
                <span v-if="item.latest_feedback" class="feedback-text" :title="item.latest_feedback.content">
                  {{ item.latest_feedback.content }}
                </span>
                <span v-else class="jc-muted">暂无反馈</span>
                <small v-if="item.latest_feedback?.created_at">{{ orderTime(item.latest_feedback.created_at) }}</small>
                <small v-else-if="item.latest_feedback">历史进展</small>
              </span>
              <el-icon class="task-arrow" aria-hidden="true"><ArrowRight /></el-icon>
            </RouterLink>
          </li>
        </ul>
        <div v-if="report.total > pageSize" class="detail-pagination">
          <el-pagination :current-page="report.page" :page-size="pageSize" :total="report.total"
                         :pager-count="5" layout="prev, pager, next" @update:current-page="changePage" />
        </div>
      </template>
      <div v-else class="task-empty">
        <el-icon aria-hidden="true"><Document /></el-icon>
        <p>{{ emptyMessage }}</p>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowRight, Document, Lock } from '@element-plus/icons-vue'
import api from '@/api/client'
import { useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { orderTime } from '@/utils/technicalOrders'

const props = defineProps({ filter: Object, month: String })
const emit = defineEmits(['clear'])
const report = ref(null)
const loading = ref(false)
const error = ref('')
const pageSize = 15
const monthLabel = computed(() => props.month?.replace(/^(\d{4})-(\d{2})$/, '$1 年 $2 月'))
const emptyMessage = computed(() => {
  if (!props.filter) return '点击工程师卡片上的任务数查看明细'
  if (loading.value) return '正在读取任务'
  return report.value?.restricted_count ? '当前没有可查看的任务' : '该工程师本月暂无此类任务'
})
let requestNumber = 0

function statusTone(item) {
  if (item.completed) return 'up'
  if (item.status === '延期' || item.status === '遇到阻碍') return 'warn'
  return item.status === '进行中' ? 'brand' : 'info'
}

async function load(page = 1, background = false) {
  const request = ++requestNumber
  if (!props.filter || !props.month) {
    report.value = null
    error.value = ''
    loading.value = false
    return
  }
  const { userId, source } = props.filter
  if (!background) {
    loading.value = true
    error.value = ''
  }
  try {
    const data = await api.get(`/technical-orders/engineers/${userId}/tasks`, {
      month: props.month, source, page, page_size: pageSize,
    }, { silent: true })
    if (request === requestNumber) {
      report.value = data
      error.value = ''
    }
  } catch (err) {
    if (request !== requestNumber) return
    if ([40301, 40401].includes(err.code)) report.value = null
    if (!background || !report.value) error.value = err.message
  } finally {
    if (request === requestNumber) loading.value = false
  }
}

function changePage(page) { load(page) }
watch(() => [props.month, props.filter?.userId, props.filter?.source].join(':'), () => {
  report.value = null
  load()
}, { immediate: true })
useBusinessRefresh(() => load(report.value?.page || 1, true), { interval: 60_000, enabled: () => Boolean(props.filter) && !loading.value })
onBeforeUnmount(() => { requestNumber++ })
</script>

<style scoped>
.engineer-task-details { min-width: 0; scroll-margin-top: calc(var(--jc-header-h) + 12px); }
.detail-header, .detail-heading { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px 12px; }
.detail-header { justify-content: space-between; padding: 16px 18px 13px; }
.detail-heading h2 { margin: 0; font-size: 17px; font-weight: 650; }
.detail-context, .result-count { margin: 4px 0 0; color: var(--jc-ink-3); font-size: 12px; }
.result-count b { color: var(--jc-brand); }
.restricted-note { display: flex; align-items: center; gap: 6px; margin: 0 18px 12px; padding: 7px 9px; background: var(--jc-surface-2); border-radius: 6px; color: var(--jc-ink-2); font-size: 12px; }
.task-results { min-height: 112px; border-top: 1px solid var(--jc-line-2); }
.error { margin: 12px 16px; width: auto; }
.task-columns, .task-row {
  display: grid;
  grid-template-columns: minmax(150px, 1.15fr) 96px minmax(200px, 1.4fr) 15px;
  align-items: center;
  gap: 8px 16px;
  padding: 12px 18px;
}
.task-columns { background: #f8f9fc; color: var(--jc-ink-3); font-size: 12px; }
.task-list { margin: 0; padding: 0; list-style: none; }
.task-list li { border-top: 1px solid var(--jc-line-2); }
.task-row { color: var(--jc-ink); font-size: 13px; }
.task-row:is(:hover, :focus-visible) { text-decoration: none; background: #f6f8fc; }
.task-row:is(:hover, :focus-visible) .task-main strong { color: var(--jc-brand); text-decoration: underline; text-underline-offset: 3px; }
.task-main, .task-feedback { display: grid; gap: 5px; min-width: 0; }
.task-main strong { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.task-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; font-size: 11px; color: var(--jc-ink-3); overflow-wrap: anywhere; }
.carryover { padding: 1px 5px; border-radius: 4px; background: var(--jc-warn-bg); color: var(--jc-warn); }
.task-status { justify-self: start; }
.task-feedback { color: var(--jc-ink-2); }
.feedback-text { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; overflow: hidden; overflow-wrap: anywhere; white-space: pre-line; line-height: 1.55; }
.task-feedback small, .task-arrow { color: var(--jc-ink-3); }
.task-empty { display: grid; min-height: 112px; place-content: center; justify-items: center; gap: 7px; padding: 12px; color: var(--jc-ink-3); font-size: 13px; }
.task-empty .el-icon { font-size: 20px; }
.task-empty p { margin: 0; }
.detail-pagination { display: flex; justify-content: flex-end; padding: 6px 16px 12px; }
@media (max-width: 710px) {
  .task-columns { display: none; }
  .task-row { grid-template-columns: minmax(0, 1fr) auto 12px; grid-template-areas: 'main status arrow' 'feedback feedback feedback'; padding: 12px; }
  .task-main { grid-area: main; }.task-status { grid-area: status; }.task-arrow { grid-area: arrow; }
  .task-feedback { grid-area: feedback; padding: 7px 9px; border-radius: 6px; background: #f8f9fc; }
  .detail-header { padding-inline: 12px; }
}
</style>
