<template>
  <div class="jc-page sync-page">
    <header class="page-heading">
      <div>
        <h1>企业微信同步</h1>
        <p>{{ info?.label ? info.label + '的来源、匹配结果与同步记录' : '按工作台模块管理企业微信资料' }}</p>
      </div>
      <div class="heading-actions" v-if="info">
        <router-link :to="returnPath" class="back-link">返回{{ info.label }}</router-link>
        <el-button v-if="info.can_manage" type="primary" :icon="Plus" :disabled="!info.connection?.available"
                   @click="binding = { source: null }">绑定资料</el-button>
      </div>
    </header>

    <div class="workspace">
      <aside class="module-picker">
        <div class="picker-head">
          <strong>工作台模块</strong>
          <el-input v-model="filter" :prefix-icon="Search" size="small" placeholder="查找模块" aria-label="查找模块" clearable />
        </div>
        <nav class="module-nav" aria-label="工作台模块">
          <div v-for="[group, items] in groups" :key="group" class="module-group">
            <span>{{ group }}</span>
            <router-link v-for="item in items" :key="item.key" :to="{ name: 'wecom-sync', params: { module: item.key } }"
                         :class="{ active: moduleKey === item.key }">{{ item.label }}</router-link>
          </div>
        </nav>
        <el-select class="mobile-picker" :model-value="moduleKey" filterable placeholder="选择工作台模块" aria-label="选择工作台模块"
                   @change="chooseModule">
          <el-option v-for="item in modules" :key="item.key" :label="item.label" :value="item.key" />
        </el-select>
      </aside>

      <main class="module-content" v-loading="loading">
        <el-result v-if="loadError" icon="warning" title="暂时无法打开同步资料" :sub-title="loadError">
          <template #extra><el-button @click="reload()">重试</el-button></template>
        </el-result>
        <template v-else-if="info">
          <div class="connection" v-if="info.can_manage">
            <span class="indicator" :class="{ online: info.connection?.available }" />
            <strong>聚成数智管理员</strong>
            <span>{{ info.connection?.available ? '机器人已连接' : info.connection?.message }}</span>
          </div>
          <section class="surface sources">
            <div class="section-title">
              <div><h2>{{ info.label }}的资料来源</h2><p>在线文档、智能文档、表格和微盘文件</p></div>
              <span class="source-count">{{ info.sources.length + Number(!!info.existing_workbook) }} 份</span>
            </div>
            <div v-if="info.existing_workbook" class="source-tile existing">
              <div class="file-icon"><el-icon :size="19"><Grid /></el-icon></div>
              <div class="tile-name">
                <strong>{{ info.existing_workbook.title }}</strong>
                <small>已有固定来源 · 最近同步 {{ when(info.existing_workbook.synced_at) }}</small>
              </div>
              <div class="source-actions">
                <el-button v-if="info.existing_workbook.original_url" tag="a" :href="info.existing_workbook.original_url"
                           :icon="Link" target="_blank" rel="noopener noreferrer" size="small" plain>打开企微原文件</el-button>
                <router-link :to="returnPath">查看业务数据</router-link>
              </div>
            </div>
            <button v-for="source in info.sources" :key="source.id" class="source-tile" type="button"
                    :class="{ selected: active?.id === source.id }" @click="selectSource(source.id)">
              <div class="file-icon"><el-icon :size="19"><component :is="source.mode === 'table' ? Grid : Document" /></el-icon></div>
              <div class="tile-name">
                <strong>{{ source.title }}</strong>
                <small>{{ types[source.kind] || source.kind }}{{ source.sheet_name ? ' · ' + source.sheet_name : '' }}</small>
              </div>
              <span :class="['badge', stateTone(source)]">{{ sourceState(source) }}</span>
              <el-icon class="tile-arrow"><ArrowRight /></el-icon>
            </button>
            <div v-if="!info.sources.length && !info.existing_workbook" class="empty-source">
              <el-icon :size="26"><DocumentAdd /></el-icon>
              <div>
                <strong>暂无已接入的资料</strong>
                <p v-if="info.can_manage">搜索资料名或粘贴企微链接，选定子表和字段后读取预览。</p>
                <p v-else>此模块可查看管理员发布并授权的同步资料。</p>
              </div>
            </div>
          </section>

          <section v-if="active" class="surface data-surface">
            <div class="section-title">
              <div class="active-title">
                <h2>{{ active.title }}</h2>
                <p>{{ active.published_at ? '最近发布 ' + when(active.published_at) : '待首次核对发布' }}
                  <template v-if="active.sync_block"> · 同步暂停，正在显示上次发布的记录</template>
                  <template v-else-if="active.automatic"> · 每 {{ active.interval_minutes / 60 }} 小时</template></p>
              </div>
              <div class="inline-actions">
                <el-button v-if="active.original_url" tag="a" :href="active.original_url" target="_blank" rel="noopener noreferrer"
                           :icon="Link" plain>打开企微原文件</el-button>
                <el-button v-else-if="active.can_download_original" :icon="Download" :loading="work === 'original'"
                           @click="downloadOriginal">下载企微原件</el-button>
                <el-button v-if="manageable && !active.sync_block" :icon="Refresh" :disabled="running" :loading="work === 'run'" @click="start()">读取预览</el-button>
                <el-button v-if="manageable && active.sync_block" type="primary" :disabled="running || !!work" @click="editMapping">重新核对来源</el-button>
              </div>
            </div>

            <el-alert v-if="errorText" type="warning" :title="errorText" :closable="false" show-icon>
              <a v-if="authUrl" :href="authUrl" target="_blank" rel="noopener noreferrer">{{ authLabel || '前往企业微信授权' }}</a>
            </el-alert>
            <el-progress v-if="running" :percentage="100" :show-text="false" :indeterminate="true" :duration="2" />

            <WecomSyncReview v-if="manageable" :source="active" :run="run" :vehicle-allowed="vehicleAllowed"
              :busy="running || !!work" @review="reviewRows" @edit="editMapping" @reload="start()" />
            <el-tabs v-model="tab" class="sync-tabs">
              <el-tab-pane label="已同步资料" name="records">
                <div class="data-actions" v-if="active.mode === 'table'">
                  <el-checkbox v-model="retained" @change="loadRecords(1)">包括源表已移除的记录</el-checkbox>
                  <el-dropdown v-if="active.published_at && Object.keys(info.finance_kinds).length" trigger="click" @command="financeDraft">
                    <el-button :loading="work === 'finance'">送财务核对</el-button>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item v-for="[key, label] in Object.entries(info.finance_kinds)" :key="key" :command="key">{{ label }}</el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                </div>
                <template v-if="active.mode === 'document' && records.items.length">
                  <div class="document-links">
                    <el-button v-for="link in records.items[0].links" :key="link.role" link type="primary"
                               @click="showRelated(records.items[0], link)">{{ link.label }} {{ link.code }}</el-button>
                  </div>
                  <pre class="document">{{ records.items[0].values.$body }}</pre>
                </template>
                <div v-else-if="active.mode === 'table' && narrow" class="record-cards" v-loading="recordsBusy">
                  <article v-for="row in records.items" :key="row.id">
                    <header><strong>源行 {{ row.position }}</strong><small v-if="!row.present" class="retained">源表已移除</small></header>
                    <dl>
                      <div v-for="field in active.fields" :key="field.id">
                        <dt>{{ field.label }}</dt><dd>{{ display(row.values[field.id]) }}</dd>
                      </div>
                    </dl>
                    <el-button v-for="link in row.links" :key="link.role" link type="primary"
                               @click="showRelated(row, link)">{{ link.label }} {{ link.code }}</el-button>
                  </article>
                  <div v-if="!records.items.length" class="small-empty">暂无已发布记录</div>
                </div>
                <el-table v-else-if="active.mode === 'table'" :data="records.items" size="small" class="data-table" empty-text="暂无已发布记录"
                          v-loading="recordsBusy">
                  <el-table-column prop="position" label="源行" width="100">
                    <template #default="{ row }"><span>{{ row.position }}</span><small v-if="!row.present" class="retained">源表已移除</small></template>
                  </el-table-column>
                  <el-table-column v-for="field in active.fields" :key="field.id" :label="field.label" min-width="135" show-overflow-tooltip>
                    <template #default="{ row }">{{ display(row.values[field.id]) }}</template>
                  </el-table-column>
                  <el-table-column label="关联" min-width="148">
                    <template #default="{ row }">
                      <el-button v-for="link in row.links" :key="link.role" link type="primary" @click="showRelated(row, link)">{{ link.code }}</el-button>
                      <span v-if="!row.links.length" class="jc-muted">—</span>
                    </template>
                  </el-table-column>
                </el-table>
                <div v-else class="small-empty">暂无已发布正文</div>
                <el-pagination v-if="records.total > records.page_size" layout="prev, pager, next" :pager-count="5"
                               :page-size="records.page_size" :total="records.total" :current-page="records.page" @current-change="loadRecords" />
              </el-tab-pane>

              <el-tab-pane v-if="manageable" label="运行与核对" name="runs">
                <div v-if="runs.length" ref="reviewStart" class="runs-controls">
                  <el-select :model-value="run?.id" placeholder="选择运行记录" aria-label="运行记录"
                             @change="id => loadRun(id)">
                    <el-option v-for="entry in runs" :key="entry.id" :value="entry.id"
                               :label="when(entry.created_at) + ' · ' + runState(entry)" />
                  </el-select>
                  <el-button v-if="nextHistory" @click="moreHistory">更早记录</el-button>
                  <el-button v-if="canPublish" type="primary" :loading="work === 'publish'" @click="start(run.id)">确认发布</el-button>
                </div>
                <template v-if="run">
                  <dl v-if="'total' in run.report" class="run-stats">
                    <div v-for="[key, label] in stats" :key="key" :class="{ flagged: key === 'review' && run.report.review }">
                      <dt>{{ label }}</dt><dd>{{ run.report[key] || 0 }}</dd>
                    </div>
                  </dl>
                  <div v-if="run.report.message && run.id !== active.current_run?.id" class="small-empty">{{ run.report.message }}</div>
                  <div v-if="run.report.review" class="data-actions">
                    <el-checkbox v-model="reviewOnly" @change="loadRun(run.id)">只看待核对</el-checkbox>
                    <span class="jc-muted">待核对行保留在本次记录中</span>
                  </div>
                  <pre v-if="active.mode === 'document' && run.items?.[0]?.values.$body" class="document">{{ run.items[0].values.$body }}</pre>
                  <div v-else-if="narrow && run.items?.length" class="record-cards" data-audit-private>
                    <article v-for="row in run.items" :key="row.position">
                      <header><b>源行 {{ row.position }}</b><span class="badge" :class="row.status === 'review' ? 'warn' : 'good'">{{ rowStatus[row.status] }}</span></header>
                      <p v-if="row.issues?.length" class="issue-detail">{{ row.issues.join('；') }}</p>
                      <dl>
                        <div v-for="field in run.report.fields || []" :key="field.id"><dt>{{ field.label }}</dt><dd>{{ display(row.values[field.id]) }}</dd></div>
                      </dl>
                    </article>
                  </div>
                  <el-table v-else-if="run.items?.length" :data="run.items" size="small" class="data-table">
                    <el-table-column prop="position" label="源行" width="90" />
                    <el-table-column label="匹配结果" width="96">
                      <template #default="{ row }"><span :class="['badge', row.status === 'review' ? 'warn' : 'good']">{{ rowStatus[row.status] }}</span></template>
                    </el-table-column>
                    <el-table-column label="核对说明" min-width="210">
                      <template #default="{ row }">{{ row.issues.join('；') || Object.values(row.links).map(link => link.code).join(' / ') || '—' }}</template>
                    </el-table-column>
                    <el-table-column v-for="field in run.report.fields || []" :key="field.id" :label="field.label" min-width="135" show-overflow-tooltip>
                      <template #default="{ row }">{{ display(row.values[field.id]) }}</template>
                    </el-table-column>
                  </el-table>
                  <p v-if="active.mode === 'document' && run.items?.[0]?.issues.length" class="subtle">{{ run.items[0].issues.join('；') }}</p>
                  <el-pagination v-if="run.total > run.page_size" layout="prev, pager, next" :pager-count="5"
                                 :page-size="run.page_size" :total="run.total" :current-page="run.page"
                                 @current-change="page => loadRun(run.id, page)" />
                </template>
                <div v-else class="small-empty">暂无运行记录</div>
              </el-tab-pane>

              <el-tab-pane v-if="manageable" label="同步设置" name="settings">
                <div class="settings-form">
                  <label><strong>定时同步</strong><el-switch v-model="settings.automatic" :disabled="!!active.sync_block && !settings.automatic" /></label>
                  <p v-if="active.sync_block" class="subtle">读取授权已变化。可先关闭定时同步并清空共享范围，或重新核对来源。</p>
                  <label><strong>读取间隔</strong><span>每 2 小时</span></label>
                  <label><strong>可查看的部门</strong>
                    <el-select v-model="settings.audience" multiple filterable placeholder="仅同步管理员可见" aria-label="可查看的部门">
                      <el-option v-for="dept in info.departments" :key="dept.id" :value="dept.id" :label="dept.name" />
                    </el-select>
                  </label>
                  <p class="subtle">{{ moduleKey === 'operations' ? '需先关联固定运营项目。部门成员需有该项目访问权限。' : '部门成员需同时拥有该模块及全量查看权限。' }}发布首版后可开启定时同步。</p>
                  <div class="inline-actions">
                    <el-button :disabled="running" @click="editMapping">{{ active.sync_block ? '重新核对来源' : '核对列映射' }}</el-button>
                    <el-button type="primary" :loading="work === 'settings'" :disabled="!!active.sync_block && (settings.automatic || settings.audience.length > 0)" @click="saveSettings">保存设置</el-button>
                  </div>
                </div>
              </el-tab-pane>
            </el-tabs>
          </section>
        </template>
      </main>
    </div>
    <WecomSyncBinding v-if="binding && info?.can_manage && (!binding.source || manageable)" :module="info" :source="binding.source" :review="binding.review" @close="binding = null" @saved="onBound" />
    <el-dialog v-model="relatedOpen" width="min(720px, 96vw)" :title="relatedLink?.label + ' ' + relatedLink?.code" destroy-on-close>
      <div class="related" v-loading="relatedBusy">
        <router-link v-if="relatedLink?.path" :to="relatedLink.path" @click="relatedOpen = false">查看工作台业务记录</router-link>
        <div v-for="record in related.items" :key="record.id" class="related-item">
          <router-link :to="{ name: 'wecom-sync', params: { module: record.module }, query: { source: record.source } }"
                       @click="relatedOpen = false">{{ record.title }}</router-link>
          <span class="jc-muted">{{ moduleName(record.module) }} · {{ record.position }}</span>
        </div>
        <p v-if="!related.items.length && !relatedBusy" class="subtle">其他已同步资料暂无此关联。</p>
        <el-pagination v-if="related.total > related.page_size" layout="prev, pager, next" :pager-count="5"
                       :page-size="related.page_size" :total="related.total" :current-page="related.page" @current-change="loadRelated" />
      </div>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowRight, Document, DocumentAdd, Download, Grid, Link, Plus, Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { useAuth } from '@/store/auth'
import WecomSyncReview from '@/components/WecomSyncReview.vue'
import WecomSyncBinding from '@/components/WecomSyncBinding.vue'

const route = useRoute(), router = useRouter(), auth = useAuth()
const modules = ref([]), info = ref(null), filter = ref(''), selected = ref(null), loading = ref(false), loadError = ref('')
const binding = ref(null), work = ref(''), problem = ref(null), tab = ref('records')
const empty = () => ({ items: [], page: 1, total: 0, page_size: 20 })
const records = ref(empty()), recordsBusy = ref(false), retained = ref(false)
const runs = ref([]), nextHistory = ref(null), run = ref(null), reviewOnly = ref(false)
const settings = reactive({ automatic: false, interval_minutes: 120, audience: [] })
const related = ref(empty()), relatedOpen = ref(false), relatedBusy = ref(false), relatedLink = ref(null)
const screen = window.matchMedia('(max-width: 760px)')
const narrow = ref(screen.matches)
const onScreenChange = event => { narrow.value = event.matches }
const moduleKey = computed(() => String(route.params.module || ''))
const base = computed(() => '/wecom-sync/modules/' + moduleKey.value)
const active = computed(() => info.value?.sources.find(source => source.id === selected.value) || null)
const sourcePath = computed(() => base.value + '/sources/' + active.value?.id)
const vehicleAllowed = computed(() => auth.hasSection('hr', 'vehicles'))
const manageable = computed(() => info.value?.can_manage === true && active.value?.can_manage === true)
const running = computed(() => ['queued', 'running'].includes(active.value?.current_run?.status))
const canPublish = computed(() => manageable.value && run.value?.id === active.value?.current_run?.id && run.value?.status === 'ready' &&
  run.value.report.eligible > 0 && run.value.revision === active.value.revision && !running.value)
const errorText = computed(() => problem.value?.message || active.value?.sync_block || active.value?.current_run?.report?.message)
const authUrl = computed(() => problem.value?.data?.authorization_url || active.value?.current_run?.report?.authorization_url)
const authLabel = computed(() => problem.value?.data?.authorization_label || active.value?.current_run?.report?.authorization_label)
const returnPath = computed(() => moduleKey.value === 'competitor_projects' ? '/tender-projects?view=competitors' : info.value?.path || '/')
const groups = computed(() => {
  const result = new Map()
  for (const item of modules.value.filter(item => item.label.toLowerCase().includes(filter.value.trim().toLowerCase()))) {
    if (!result.has(item.group)) result.set(item.group, [])
    result.get(item.group).push(item)
  }
  return [...result]
})
const types = { sheet: '在线表格', smartsheet: '智能表格', smartpage: '智能文档', doc: '在线文档', file: '微盘文件' }
const runNames = { queued: '等待读取', running: '读取中', ready: '待核对', published: '已发布', unchanged: '无变更', error: '读取中断' }
const rowStatus = { new: '新增', updated: '更新', unchanged: '一致', review: '待核对' }
const stats = [['total', '读取行'], ['new', '新增'], ['updated', '更新'], ['unchanged', '一致'], ['review', '待核对'], ['missing', '源表移除']]
const timeFormat = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const when = time => time ? timeFormat.format(new Date(time)) : '—'
const display = value => value === null || value === undefined || value === '' ? '—' : String(value)
const runState = entry => runNames[entry.status] || entry.status
const moduleName = key => modules.value.find(item => item.key === key)?.label || key
let generation = 0, timer, routeRequest = 0
let recordRequest = 0, runRequest = 0, relatedRequest = 0

function sourceState(source) {
  if (source.sync_block) return '需核对授权'
  if (['queued', 'running', 'error'].includes(source.current_run?.status)) return runState(source.current_run)
  if (source.current_run?.report?.review) return '有待核对'
  if (source.automatic) return '定时同步'
  return source.published_at ? '已发布' : '待首次发布'
}
function stateTone(source) {
  if (source.sync_block || source.current_run?.status === 'error' || source.current_run?.report?.review) return 'warn'
  return source.published_at ? 'good' : ''
}
function chooseModule(key) { router.push({ name: 'wecom-sync', params: { module: key } }) }

async function reload({ quiet = false } = {}) {
  if (!moduleKey.value) return
  const request = ++routeRequest
  if (!quiet) { loading.value = true; loadError.value = '' }
  try {
    const response = await api.get(base.value, undefined, { silent: true })
    if (request !== routeRequest) return
    info.value = response
    const preferred = selected.value || Number(route.query.source)
    const id = response.sources.find(item => item.id === preferred)?.id || response.sources[0]?.id || null
    if (selected.value !== id) selectSource(id)
  } catch (e) {
    if (!quiet && request === routeRequest) loadError.value = e.message
  } finally {
    if (!quiet && request === routeRequest) loading.value = false
  }
}

async function loadRecords(page = 1) {
  if (!active.value) return
  const request = ++recordRequest
  recordsBusy.value = true
  try {
    const response = await api.get(sourcePath.value + '/records', { page, retained: retained.value }, { silent: true })
    if (request === recordRequest) {
      if (!vehicleAllowed.value) {
        for (const row of response.items || []) row.links = (row.links || []).filter(link => link.role !== 'vehicle')
      }
      records.value = response
    }
  } catch (e) { if (request === recordRequest) problem.value = e }
  finally { if (request === recordRequest) recordsBusy.value = false }
}

async function loadRun(id, page = 1) {
  if (!id || !manageable.value) return
  const request = ++runRequest
  try {
    const response = await api.get(sourcePath.value + '/runs/' + id, { page, review: reviewOnly.value }, { silent: true })
    if (request === runRequest && manageable.value) {
      if (!vehicleAllowed.value) {
        for (const row of response.items || []) if (row.links?.vehicle) delete row.links.vehicle
      }
      run.value = response
    }
  } catch (e) { if (request === runRequest) problem.value = e }
}

async function loadRuns(before) {
  if (!manageable.value) return
  const selectedGeneration = generation
  try {
    const response = await api.get(sourcePath.value + '/runs', { before }, { silent: true })
    if (selectedGeneration !== generation) return
    runs.value = before ? [...runs.value, ...response.items] : response.items
    nextHistory.value = response.next
    if (!before && runs.value[0]) await loadRun(runs.value[0].id)
  } catch (e) { if (selectedGeneration === generation) problem.value = e }
}
function moreHistory() { return loadRuns(nextHistory.value) }

function selectSource(id) {
  generation++
  recordRequest++
  runRequest++
  selected.value = id
  problem.value = null
  retained.value = false
  reviewOnly.value = false
  records.value = empty()
  runs.value = []
  nextHistory.value = null
  run.value = null
  tab.value = active.value?.published_at ? 'records' : active.value?.can_manage ? 'runs' : 'records'
  if (active.value) {
    Object.assign(settings, { automatic: !!active.value.automatic, interval_minutes: active.value.interval_minutes || 120,
      audience: [...(active.value.audience || [])] })
    loadRecords()
    loadRuns()
  }
}

async function operate(action, request) {
  if (!active.value || work.value) return
  const selectedGeneration = generation
  work.value = action
  problem.value = null
  try { await request() }
  catch (e) { if (selectedGeneration === generation) problem.value = e }
  finally { work.value = '' }
}

const reviewStart = ref(null)
async function reviewRows() {
  if (!manageable.value || !active.value.current_run?.id || running.value) return
  tab.value = 'runs'
  reviewOnly.value = true
  const expected = generation
  await loadRun(active.value.current_run.id)
  await nextTick()
  if (narrow.value && expected === generation) reviewStart.value?.scrollIntoView({block:'start'})
}

function editMapping() {
  if (manageable.value && !running.value) binding.value = { source:active.value, review:true }
}

function start(previewId) {
  if (!manageable.value || active.value?.sync_block || running.value || (previewId && !canPublish.value)) return
  return operate(previewId ? 'publish' : 'run', async () => {
    const expected = generation
    const entry = await api.post(sourcePath.value + '/runs', { preview_id: previewId ?? null }, { silent: true })
    if (expected !== generation) return
    tab.value = 'runs'
    reviewOnly.value = false
    await reload({ quiet: true })
    if (expected !== generation) return
    await loadRuns()
    track(entry.id, expected)
  })
}

function track(id, expected) {
  clearTimeout(timer)
  timer = setTimeout(async () => {
    if (expected !== generation) return
    try {
      const status = await api.get(sourcePath.value + '/runs/' + id, { size: 1 }, { silent: true })
      if (expected !== generation) return
      if (['queued', 'running'].includes(status.status)) { track(id, expected); return }
      await reload({ quiet: true })
      if (expected !== generation) return
      await Promise.all([loadRuns(), loadRecords()])
    } catch (e) { if (expected === generation) problem.value = e }
  }, 1800)
}

async function onBound(source) {
  binding.value = null
  await reload({ quiet: true })
  selectSource(source.id)
  await start()
}

function saveSettings() {
  return operate('settings', async () => {
    await api.patch(sourcePath.value + '/settings', { revision: active.value.revision, ...settings }, { silent: true })
    await reload({ quiet: true })
    ElMessage.success('同步设置已保存')
  })
}

function financeDraft(kind) {
  return operate('finance', async () => {
    const draft = await api.post(sourcePath.value + '/finance-draft', { kind }, { silent: true })
    router.push({ path: info.value.path, query: { ledger: draft.kind, wecom_draft: draft.id } })
  })
}

function downloadOriginal() {
  return operate('original', () => api.download(sourcePath.value + '/original'))
}

function showRelated(record, link) {
  if (link.role === 'vehicle' && !vehicleAllowed.value) return
  relatedLink.value = { ...link, record: record.id, pathBase: sourcePath.value }
  related.value = empty()
  relatedOpen.value = true
  loadRelated(1)
}

async function loadRelated(page) {
  const request = ++relatedRequest, link = relatedLink.value
  relatedBusy.value = true
  try {
    const response = await api.get(link.pathBase + '/records/' + link.record + '/related', { role: link.role, page })
    if (request === relatedRequest) related.value = response
  } catch { /* API client reports the error. */ }
  finally { if (request === relatedRequest) relatedBusy.value = false }
}

watch([moduleKey, () => auth.profile?.permission_revision], () => {
  relatedRequest++
  relatedOpen.value = false
  relatedLink.value = null
  related.value = empty()
  clearTimeout(timer)
  generation++
  routeRequest++
  binding.value = null
  info.value = null
  selectSource(null)
  reload()
}, { immediate: true })
watch(() => route.query.source, value => {
  const id = Number(value)
  if (id && info.value?.sources.some(source => source.id === id)) selectSource(id)
})
watch(() => active.value?.current_run?.id, id => { if (id && running.value) track(id, generation) })

onMounted(async () => {
  screen.addEventListener('change', onScreenChange)
  try {
    modules.value = await api.get('/wecom-sync/modules')
    if (!moduleKey.value && modules.value[0]) chooseModule(modules.value[0].key)
  } catch (e) { loadError.value = e.message }
})
onBeforeUnmount(() => {
  screen.removeEventListener('change', onScreenChange)
  clearTimeout(timer)
  generation++
  routeRequest++
  runRequest++
  recordRequest++
})
</script>

<style scoped>
.sync-page { max-width: min(1600px, 100%); padding-top: 25px; }
.page-heading { display: flex; justify-content: space-between; align-items: flex-end; gap: 16px; margin-bottom: 22px; }
.page-heading h1 { margin: 0; font-size: clamp(23px, 2.25vw, 32px); font-weight: 700; line-height: 1.25; }
.page-heading p, .section-title p { margin: 5px 0 0; color: var(--jc-ink-3); font-size: 13px; line-height: 1.5; }
.heading-actions, .inline-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.back-link { font-size: 13px; color: var(--jc-ink-2); }
.workspace { display: grid; grid-template-columns: 206px minmax(0, 1fr); gap: 16px; align-items: start; }
.module-picker, .surface { background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: 12px; min-width: 0; }
.module-picker { padding: 14px 10px 10px; position: sticky; top: calc(var(--jc-header-h) + 14px); }
.picker-head { display: grid; gap: 9px; padding: 0 4px 10px; }
.module-nav { min-height: 300px; max-height: 65vh; overflow: auto; }
.module-group { display: grid; padding-bottom: 7px; }
.module-group > span { color: var(--jc-ink-3); font-size: 11px; padding: 8px 10px 4px; }
.module-group a { color: var(--jc-ink-2); display: block; padding: 6px 10px; min-height: 31px; border-radius: 6px; font-size: 13px; }
.module-group a:hover, .module-group a.active { background: var(--jc-brand-50); text-decoration: none; color: var(--jc-brand); }
.module-group a.active { font-weight: 650; }
.mobile-picker { display: none; }
.module-content { display: grid; gap: 12px; min-width: 0; }
.connection { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 8px 3px; font-size: 13px; color: var(--jc-ink-3); }
.connection strong { color: var(--jc-ink); }
.indicator { width: 8px; height: 8px; border-radius: 50%; background: #a26326; }
.indicator.online { background: #347a61; }
.surface { padding: 16px; }
.section-title { display: flex; justify-content: space-between; align-items: center; gap: 13px; margin-bottom: 12px; }
.section-title h2 { margin: 0; font-size: 17px; line-height: 1.45; }
.source-count { color: var(--jc-ink-3); white-space: nowrap; font-size: 13px; }
.source-tile {
  width: 100%; text-align: left; border: 1px solid var(--jc-line-2); color: var(--jc-ink);
  background: var(--jc-surface); cursor: pointer; border-radius: 8px; display: flex; align-items: center; gap: 10px;
  padding: 9px 10px; margin-top: 7px; font: inherit;
}
.source-tile.existing { cursor: default; }
.source-tile.selected, button.source-tile:hover { border-color: var(--jc-brand); background: var(--jc-brand-50); }
.source-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.source-actions a { white-space: nowrap; font-size: 13px; }
.source-actions .el-button { margin-left: 0; }
.file-icon { width: 34px; height: 34px; border-radius: 7px; display: grid; place-items: center; flex: 0 0 auto; color: var(--jc-brand); background: var(--jc-brand-50); }
.tile-name { display: grid; gap: 2px; flex: 1; min-width: 0; }
.tile-name strong { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.tile-name small { color: var(--jc-ink-3); font-size: 12px; overflow-wrap: anywhere; }
.tile-arrow { flex: 0 0 auto; color: var(--jc-ink-3); }
.badge { background: var(--jc-surface-2); color: var(--jc-ink-3); border-radius: 5px; padding: 2px 6px; white-space: nowrap; font-size: 11px; }
.badge.good { color: #1e6449; background: #e6f2eb; }
.badge.warn { color: #865016; background: #fff1d8; }
.empty-source { display: flex; align-items: center; gap: 12px; padding: 20px 14px; border: 1px dashed var(--jc-line); border-radius: 8px; color: var(--jc-ink-3); }
.empty-source strong { color: var(--jc-ink); font-size: 14px; }
.empty-source p { margin: 5px 0 0; font-size: 13px; }
.active-title { min-width: 0; overflow-wrap: anywhere; }
.data-actions, .runs-controls { display: flex; gap: 10px; align-items: center; justify-content: space-between; margin: 5px 0 9px; flex-wrap: wrap; }
.runs-controls .el-select { max-width: 260px; min-width: 190px; flex: 1; }
.data-actions > .jc-muted { font-size: 12px; }
.run-stats { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 6px; margin: 9px 0; }
.run-stats div { padding: 10px; border-radius: 7px; background: var(--jc-surface-2); }
.run-stats dt { color: var(--jc-ink-3); font-size: 12px; }
.run-stats dd { margin: 3px 0 0; font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.run-stats .flagged { background: #fff1d8; }
.data-table { width: 100%; border-top: 1px solid var(--jc-line-2); }
.record-cards { display: grid; gap: 9px; }
.record-cards article { padding: 10px; border: 1px solid var(--jc-line-2); border-radius: 8px; }
.runs-controls { scroll-margin-top:72px; }
.issue-detail { color:#865016; font-size:13px; overflow-wrap:anywhere; line-height:1.6; }
.record-cards header { display: flex; gap: 8px; align-items: center; font-size: 13px; }
.record-cards dl { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin: 9px 0; }
.record-cards dt { color: var(--jc-ink-3); font-size: 12px; }
.record-cards dd { margin: 2px 0 0; overflow-wrap: anywhere; font-size: 13px; }
.retained { display: block; color: #865016; }
.document { line-height: 1.65; border-radius: 8px; padding: 13px; background: var(--jc-surface-2); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 64vh; overflow: auto; margin: 8px 0 0; font: inherit; }
.small-empty { color: var(--jc-ink-3); text-align: center; padding: 22px 6px; }
.settings-form { display: grid; gap: 10px; max-width: 540px; }
.settings-form label { display: grid; grid-template-columns: 108px minmax(0, 1fr); align-items: center; gap: 8px; min-height: 32px; font-size: 13px; }
.subtle { margin: 3px 0; color: var(--jc-ink-3); font-size: 13px; line-height: 1.5; }
.related { display: grid; gap: 8px; }
.related-item { display: flex; justify-content: space-between; align-items: center; gap: 9px; padding: 9px; border: 1px solid var(--jc-line); border-radius: 6px; }
.el-pagination { margin-top: 9px; }
@media (max-width: 760px) {
  .workspace { grid-template-columns: minmax(0, 1fr); gap: 10px; }
  .module-picker { position: static; padding: 8px 10px; }
  .module-nav, .picker-head { display: none; }
  .mobile-picker { display: block; width: 100%; }
  .page-heading { flex-wrap: wrap; align-items: flex-start; margin-bottom: 12px; }
  .surface { padding: 12px; }
  .run-stats { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .section-title { align-items: flex-start; flex-wrap: wrap; }
  .tile-arrow { display: none; }
}
@media (max-width: 510px) {
  .source-tile.existing { flex-wrap: wrap; }
  .source-tile.existing .tile-name { flex-basis: calc(100% - 44px); }
  .source-actions { padding-left: 44px; }
}
</style>
