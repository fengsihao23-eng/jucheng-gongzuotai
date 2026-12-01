<template>
  <section aria-label="对手信息">
    <el-alert v-if="error" :title="error" type="error" show-icon :closable="false" class="mb-16">
      <el-button link type="primary" @click="load()">重试</el-button>
    </el-alert>
    <div v-if="data" class="jc-grid c4 summary-cards mb-16" aria-label="对手信息统计">
      <Kpi label="对手项目" :value="data.stats.records" unit="条" />
      <Kpi label="涉及学校" :value="data.stats.schools" unit="所" />
      <Kpi label="竞争对手" :value="data.stats.competitors" unit="家" />
      <Kpi label="30 天内到期" :value="data.stats.expiring" unit="条" />
    </div>
    <Panel title="竞争对手" :sub="data ? `共 ${data.total} 条记录` : ''" :padding="false" :loading="loading">
      <template #extra>
        <el-button v-if="canEdit" type="primary" @click="openEditor()">添加对手</el-button>
      </template>
      <div class="filters">
        <el-input v-model.trim="keyword" clearable placeholder="搜索学校名或对手名" aria-label="搜索学校名或对手名"
                  maxlength="128" @change="applyFilters" />
        <el-date-picker v-model="signedRange" type="daterange" value-format="YYYY-MM-DD" format="YYYY-MM-DD"
                        start-placeholder="签订起始日" end-placeholder="签订截止日" range-separator="至"
                        :aria-label="['签订起始日', '签订截止日']" popper-class="competitor-range" unlink-panels
                        @change="applyFilters" />
        <el-date-picker v-model="expiresRange" type="daterange" value-format="YYYY-MM-DD" format="YYYY-MM-DD"
                        start-placeholder="到期起始日" end-placeholder="到期截止日" range-separator="至"
                        :aria-label="['到期起始日', '到期截止日']" popper-class="competitor-range" unlink-panels
                        @change="applyFilters" />
      </div>
      <el-table :data="data?.items || []" row-key="id" @sort-change="sortRows" @row-contextmenu="competitorMenu"
                :empty-text="data?.total || keyword || signedRange || expiresRange ? '没有符合条件的对手记录' : '暂无对手记录'">
        <el-table-column label="序号" width="66" align="center">
          <template #default="{ $index }">{{ ((data?.page || 1) - 1) * pageSize + $index + 1 }}</template>
        </el-table-column>
        <el-table-column prop="school_name" label="学校名" min-width="174" sortable="custom" show-overflow-tooltip />
        <el-table-column prop="competitor_name" label="对手名" min-width="168" sortable="custom">
          <template #default="{ row }">
            <button v-record-delete="competitorRemoval(row)" type="button" class="text-link" :aria-label="`查看对手 ${row.competitor_name} · ${row.school_name}`"
                    @click="openDetail(row)">{{ row.competitor_name }}</button>
          </template>
        </el-table-column>
        <el-table-column label="签订合同时间" width="132">
          <template #default="{ row }"><span class="jc-num">{{ row.signed_on || '—' }}</span></template>
        </el-table-column>
        <el-table-column label="到期时间" width="127">
          <template #default="{ row }"><span class="jc-num">{{ row.expires_on || '—' }}</span></template>
        </el-table-column>
        <el-table-column label="最新动态" min-width="250">
          <template #default="{ row }">
            <p v-if="row.latest_update" class="latest-update">{{ row.latest_update }}</p>
            <span v-else class="jc-muted">暂无动态</span>
            <div class="update-actions">
              <el-button v-if="canFeedback" link type="primary" @click="openDetail(row)">追加动态</el-button>
              <el-button v-else-if="row.latest_update" link type="primary" @click="openDetail(row)">查看动态</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
      <div v-if="data?.total > pageSize" class="pagination">
        <el-pagination :current-page="page" :total="data.total" :page-size="pageSize" :pager-count="5"
                       layout="prev, pager, next" @update:current-page="changePage" />
      </div>
    </Panel>

    <RecordDetailDialog v-model="detailOpen" ref="recordDialog" dialog-title="对手信息" feedback-title="动态反馈"
                        task-feedback :target="detail && { kind: 'competitor-project', id: detail.id }"
                        :heading="detail?.competitor_name" :removal="detail && competitorRemoval(detail)"
                        :history-removal="updateRemoval" @saved="load(true)" @closed="detail = null">
      <template v-if="canEdit && detail" #actions>
        <el-button plain @click="openEditor(detail)">编辑基本信息</el-button>
      </template>
    </RecordDetailDialog>

    <el-dialog v-model="editorOpen" :title="editing ? '编辑对手信息' : '添加对手信息'" append-to-body destroy-on-close
               width="min(570px, calc(100vw - 24px))" :close-on-click-modal="false"
               :close-on-press-escape="!saving" :show-close="!saving">
      <el-form ref="editorForm" :model="form" label-position="top" @submit.prevent="saveProject">
        <el-form-item label="学校名" prop="school_name" :rules="[{ required: true, whitespace: true, message: '请填写学校名' }]">
          <el-input v-model.trim="form.school_name" aria-label="学校名" maxlength="128" />
        </el-form-item>
        <el-form-item label="对手名" prop="competitor_name" :rules="[{ required: true, whitespace: true, message: '请填写对手名' }]">
          <el-input v-model.trim="form.competitor_name" aria-label="对手名" maxlength="128" />
        </el-form-item>
        <div class="date-fields">
          <el-form-item label="签订合同时间">
            <el-date-picker v-model="form.signed_on" type="date" value-format="YYYY-MM-DD" aria-label="签订合同时间"
                            placeholder="选择签订日期" />
          </el-form-item>
          <el-form-item label="到期时间" :error="dateError">
            <el-date-picker v-model="form.expires_on" type="date" value-format="YYYY-MM-DD" aria-label="到期时间"
                            placeholder="选择到期日期" />
          </el-form-item>
        </div>
        <el-form-item v-if="!editing && canFeedback" label="最新动态">
          <el-input v-model.trim="form.initial_update" type="textarea" :rows="3" maxlength="6000" aria-label="最新动态" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button :disabled="saving" @click="editorOpen = false">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="!!dateError" @click="saveProject">保存</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import RecordDetailDialog from '@/components/records/RecordDetailDialog.vue'
import { useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { recordRemoval, rowDeletion } from '@/composables/useRecordDeletion'
import { useAuth } from '@/store/auth'

const endpoint = '/competitor-projects'
const emit = defineEmits(['changed'])
const auth = useAuth()
const canEdit = computed(() => auth.can('competitor_projects:write'))
const canFeedback = computed(() => auth.can('competitor_projects:feedback'))
const canDelete = computed(() => auth.canDelete('competitor_projects:delete'))
const data = ref(null)
const error = ref('')
const loading = ref(false)
const keyword = ref('')
const signedRange = ref(null)
const expiresRange = ref(null)
const page = ref(1)
const pageSize = 20
const sort = reactive({ sort_by: 'updated_at', direction: 'desc' })
let listVersion = 0

async function load(quiet = false) {
  const request = ++listVersion
  loading.value = !quiet
  try {
    const result = await api.get(endpoint, {
      keyword: keyword.value || undefined, signed_from: signedRange.value?.[0], signed_to: signedRange.value?.[1],
      expires_from: expiresRange.value?.[0], expires_to: expiresRange.value?.[1],
      ...sort, page: page.value, page_size: pageSize,
    }, { silent: true })
    if (request === listVersion) {
      const lastPage = Math.max(1, Math.ceil(result.total / pageSize))
      if (page.value > lastPage) {
        page.value = lastPage
        return load(quiet)
      }
      data.value = result
      error.value = ''
    }
  } catch (err) {
    if (request === listVersion) error.value = err.message
  } finally {
    if (request === listVersion) loading.value = false
  }
}

function applyFilters() {
  page.value = 1
  return load()
}

function sortRows({ prop, order }) {
  sort.sort_by = order ? prop : 'updated_at'
  sort.direction = order === 'ascending' ? 'asc' : 'desc'
  applyFilters()
}

function changePage(value) {
  if (page.value === value) return
  page.value = value
  load()
}

const detailOpen = ref(false)
const detail = ref(null)
const recordDialog = ref(null)

const competitorRemoval = row => canDelete.value ? recordRemoval(
  'competitor-project', row.id, `${row.school_name} · ${row.competitor_name}`, async () => {
    if (detail.value?.id === row.id) {
      detailOpen.value = false
    }
    emit('changed')
    await load()
  }, { title: '删除对手信息' },
) : null
const competitorMenu = rowDeletion(competitorRemoval)
function updateRemoval(entry) {
  const ident = /^competitor-(\d+)$/.exec(entry.legacy_key || entry.key)?.[1]
  const dynamic = entry.action === 'progress'
  return canDelete.value && recordRemoval(dynamic ? 'competitor-update' : 'competitor-discussion',
    dynamic ? ident : entry.id, entry.content.slice(0, 80), async () => {
    await recordDialog.value?.reloadHistory()
    await load(true)
  }, {
    title: dynamic ? '删除对手动态' : '删除对手留言',
    description: entry.action === 'request' ? '确认删除这条要求及其回复？历史记录保留供追溯。' : undefined,
  })
}

function openDetail(row) {
  detail.value = { ...row }
  detailOpen.value = true
}

const editorOpen = ref(false)
const editorForm = ref()
const editing = ref(null)
const saving = ref(false)
const form = reactive({ school_name: '', competitor_name: '', signed_on: null, expires_on: null, initial_update: '' })
const dateError = computed(() => form.signed_on && form.expires_on && form.expires_on < form.signed_on
  ? '到期时间不能早于签订合同时间' : '')

function openEditor(row = null) {
  editing.value = row
  Object.assign(form, {
    school_name: row?.school_name || '', competitor_name: row?.competitor_name || '',
    signed_on: row?.signed_on || null, expires_on: row?.expires_on || null, initial_update: '',
  })
  editorOpen.value = true
}

async function saveProject() {
  if (saving.value || dateError.value) return
  saving.value = true
  try {
    if (!await editorForm.value.validate().catch(() => false)) return
    const { initial_update, ...fields } = form
    if (editing.value) {
      const row = await api.put(`${endpoint}/${editing.value.id}`, { ...fields, expected_revision: editing.value.revision })
      if (detail.value?.id === row.id) {
        Object.assign(detail.value, row)
        await recordDialog.value?.reload()
      }
    } else {
      await api.post(endpoint, { ...fields, initial_update })
    }
    ElMessage.success('对手信息已保存')
    editorOpen.value = false
    emit('changed')
    await applyFilters()
  } catch {
    // Leave the editor open so failed saves can be corrected and retried.
  } finally {
    saving.value = false
  }
}

onMounted(load)
useBusinessRefresh(() => load(true), { enabled: () => !loading.value && !editorOpen.value })
defineExpose({ load, loading })
</script>

<style scoped>
.filters { display: flex; flex-wrap: wrap; gap: 10px; padding: 14px 16px; }
.filters .el-input { width: 230px; }
.filters .el-date-editor { width: 272px; max-width: 100%; }
.pagination { display: flex; justify-content: flex-end; padding: 12px 16px; }
.text-link { color: var(--jc-brand); border: 0; padding: 0; background: none; text-align: left; font: inherit; cursor: pointer; overflow-wrap: anywhere; }
.text-link:hover { text-decoration: underline; }
.latest-update { margin: 0; overflow: hidden; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; white-space: pre-wrap; overflow-wrap: anywhere; }
.update-actions .el-button { margin-right: 12px; margin-left: 0; }
.date-fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.date-fields .el-date-editor { width: 100%; }
@media (max-width: 720px) {
  .summary-cards { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .filters .el-input, .filters .el-date-editor { width: 100%; }
}
@media (max-width: 650px) {
  :global(.competitor-range .el-date-range-picker) { width: min(324px, calc(100vw - 24px)); max-height: 70vh; overflow: auto; }
  :global(.competitor-range .el-date-range-picker__body) { display: block; }
  :global(.competitor-range .el-date-range-picker__content) { display: block; width: 100%; }
}
</style>
