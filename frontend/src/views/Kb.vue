<!-- 企业知识库。部门和写入能力以本次接口响应为准。 -->
<template>
  <section class="kb-page" aria-label="知识库">
    <div class="jc-page">
      <header class="titlebar">
        <h1>知识库</h1>
        <span class="total">{{ meta.total_docs ?? '—' }} 篇文档</span>
        <div class="create">
          <KnowledgeShare v-slot="{ open }">
            <el-button class="share-entry" :icon="Connection" @click="open()">跨部门申请</el-button>
          </KnowledgeShare>
          <el-button :icon="Upload" :disabled="!meta.departments" @click="openUpload(category, subcategory)">上传文档</el-button>
          <el-button type="primary" :icon="Plus" @click="newEntry">新建知识</el-button>
        </div>
      </header>
      <div v-if="directReceipt && !formDlg" class="import-receipt" role="status">
        <el-icon><CircleCheckFilled /></el-icon>
        <span>{{ directReceipt }}</span>
        <el-button v-if="tab !== 'mine'" link type="primary" @click="tab = 'mine'; onTab('mine')">查看我的上传</el-button>
        <button class="dismiss" type="button" aria-label="关闭导入结果" @click="directReceipt = ''"><el-icon><Close /></el-icon></button>
      </div>
      <el-tabs v-model="tab" @tab-change="onTab">
        <el-tab-pane label="浏览与检索" name="browse" />
        <el-tab-pane :label="`我上传的${meta.my_uploads ? '（' + meta.my_uploads + '）' : ''}`" name="mine" />
        <el-tab-pane v-if="isReviewer" :label="`待我审核${meta.pending_review ? '（' + meta.pending_review + '）' : ''}`" name="review" />
        <el-tab-pane v-if="isReviewer" label="已下架" name="archived" />
        <el-tab-pane v-if="meta.can_manage" label="分类管理" name="categories" />
      </el-tabs>
      <template v-if="tab === 'browse'">
        <div class="tools">
          <div class="search">
            <el-icon><Search /></el-icon>
            <input v-model="q" aria-label="检索知识库" type="search" maxlength="200" placeholder="筛标题或摘要，回车搜全文"
              @keyup.enter="runSearch" @keydown.esc="clearSearch" @input="resetSearch" />
            <button type="button" @click="runSearch">检索</button>
          </div>
          <div class="modes" role="group" aria-label="视图切换">
            <button v-for="v in modes" :key="v.id" :title="v.label + '视图'" :aria-label="v.label + '视图'"
              :aria-pressed="!searched && mode === v.id" type="button" @click="setMode(v.id)">
              <svg v-if="v.id === 'flow'" width="17" height="17" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.45" stroke-linejoin="round">
                <path d="m1 3 3 1v10l-3 1ZM17 3l-3 1v10l3 1Z"/><rect x="6.3" y="3.5" width="5.4" height="11" rx=".8" />
              </svg>
              <el-icon v-else><component :is="v.icon" /></el-icon>
              <span>{{ v.label }}</span>
            </button>
          </div>
        </div>
        <div class="filters">
          <el-select :model-value="department" aria-label="筛选部门" filterable placeholder="全部部门" @change="changeDepartment">
            <el-option value="" label="全部部门" />
            <el-option v-for="d in departments" :key="d.code" :value="d.code" :label="d.label">{{ d.label }} · {{ d.count }}</el-option>
          </el-select>
          <el-select :model-value="category || ''" aria-label="筛选分类" placeholder="全部分类" @change="pick($event || null)">
            <el-option value="" label="全部分类" />
            <el-option v-for="c in categories" :key="c.name" :value="c.name" :label="c.name">{{ c.name }} · {{ c.count }}</el-option>
          </el-select>
          <el-select v-if="children.length" :model-value="subcategory || ''" aria-label="筛选子分类" placeholder="全部子分类" @change="pick(category, $event || null)">
            <el-option value="" label="全部子分类" />
            <el-option v-for="s in children" :key="s.id" :value="s.name" :label="s.name">{{ s.name }} · {{ s.count }}</el-option>
          </el-select>
          <span v-if="!searched" class="result-count">{{ filteredDocs.length }} 篇</span>
          <button v-if="department || category || q" type="button" @click="clearFilters">清除筛选</button>
        </div>
        <Panel v-if="searched" title="检索结果" :sub="`「${lastQ}」${scopeText} · ${results.length} 条`" :loading="loading">
          <template #extra><el-button link type="primary" @click="clearSearch">返回浏览</el-button></template>
          <div v-if="!results.length && !loading" class="jc-muted empty">{{ searchError || '没有找到相关内容，试试其他关键词或分类。' }}</div>
          <article v-for="r in results" :key="r.chunk_id" v-record-delete="documentRemoval(r)" class="hit">
            <div class="jc-row between">
              <button type="button" class="t" @click="openDoc(r.doc_id, r.seq)">{{ r.title }}</button>
              <span class="jc-num jc-small jc-muted">相关度 {{ r.score.toFixed(1) }}</span>
            </div>
            <div class="meta-row jc-small">
              <StatusPill v-if="r.department_name" :text="r.department_name" />
              <StatusPill :text="r.subcategory ? `${r.category} / ${r.subcategory}` : r.category" tone="brand" />
              <span v-if="r.heading" class="jc-muted">§ {{ r.heading }}</span>
              <span v-for="t in r.tags" :key="t" class="tag">#{{ t }}</span>
            </div>
            <p class="snip" v-html="snippet(r.snippet)" />
            <el-button link type="primary" @click="openDoc(r.doc_id, r.seq)">预览原文并定位</el-button>
          </article>
        </Panel>

        <section v-else v-loading="loadingDocs" class="browse" aria-label="知识文档">
          <DocTable v-if="filteredDocs.length && mode === 'list'" :rows="filteredDocs" @open="row => openDoc(row.id)" />
          <DocumentGallery v-else-if="filteredDocs.length" :mode="mode" :docs="filteredDocs" :department-label="deptName"
            :removal="documentRemoval" @open="openDoc" @group="chooseGroup" />
          <div v-else-if="!loadingDocs && !loadError" class="no-docs">
            <el-icon><FolderOpened /></el-icon>
            <h3>{{ q ? '没有匹配的标题或摘要' : '这里还没有文档' }}</h3>
            <div v-if="q"><el-button link type="primary" @click="runSearch">改用全文检索</el-button></div>
            <div v-else>
              <el-button plain @click="openUpload(category, subcategory)">上传第一篇</el-button>
              <el-button type="primary" @click="newEntry">新建知识</el-button>
            </div>
          </div>
          <div v-else-if="loadError" class="no-docs" role="alert">
            <span>{{ loadError }}</span><el-button @click="reload()">重试</el-button>
          </div>
        </section>
        <nav class="groups" aria-label="部门和分类">
          <div v-if="departments.length" class="rail">
            <strong>部门</strong>
            <div>
              <button type="button" :aria-pressed="!department" @click="changeDepartment('')">全部 <em>{{ meta.total_docs }}</em></button>
              <button v-for="(d,i) in departments" :key="d.code" type="button" :aria-pressed="department === d.code" @click="changeDepartment(d.code)">
                <i :style="{ background: groupColor(i) }" />{{ d.label }} <em>{{ d.count }}</em>
              </button>
            </div>
          </div>
          <div v-if="categories.length" class="rail">
            <strong>分类</strong>
            <div>
              <button type="button" :aria-pressed="!category" @click="pick(null)">全部 <em>{{ docs.length }}</em></button>
              <button v-for="(c,i) in categories" :key="c.name" type="button" :aria-pressed="category === c.name" @click="pick(c.name)">
                <i :style="{ background: groupColor(i) }" />{{ c.name }} <em>{{ c.count }}</em>
              </button>
            </div>
          </div>
        </nav>
        <p v-if="meta.demo_docs" class="jc-warn jc-small">含 {{ meta.demo_docs }} 篇演示语料</p>
      </template>

      <!-- 我上传的 / 待我审核 / 已下架 -->
      <template v-else-if="['mine', 'review', 'archived'].includes(tab)">
        <section v-if="tab === 'mine' && (privateRows.length || privateIssue)" class="private-area" aria-label="仅本人可见的原件" data-audit-private>
          <h3><el-icon><Lock /></el-icon>仅本人可见的原件 <small>{{ privateRows.length || '' }}</small></h3>
          <p v-if="privateIssue">{{ privateIssue }} <el-button link type="primary" @click="loadPrivate">重试</el-button></p>
          <div v-for="row in privateRows" :key="row.id" class="private-item">
            <span><b>{{ row.title }}</b><small>{{ datetime(row.created_at) }} · {{ row.size < 1024 ? row.size + ' B' : filesize(row.size) }}</small></span>
            <el-button :icon="Download" link type="primary" :loading="downloading === row.id" :disabled="downloading !== null" @click="downloadPrivate(row)">下载原件</el-button>
          </div>
        </section>
        <Panel v-if="tab !== 'mine' || docs.length || loadingDocs || !privateRows.length" :title="TAB_TITLE[tab]" :sub="`${docs.length} 篇`" :padding="false" :loading="loadingDocs">
          <DocTable :rows="docs" show-status @open="(row) => openDoc(row.id)" />
          <div v-if="!docs.length && !loadingDocs" class="jc-muted empty">{{ tab === 'review' ? '没有待审核的文档' : '暂无' }}</div>
        </Panel>
      </template>

      <!-- 分类管理 -->
      <Panel v-else-if="tab === 'categories'" title="分类管理" sub="一级分类可设置审核人角色；内置一级分类被标书助手、客服等模块引用，不能改名或删除" :padding="false">
        <template #extra><el-button size="small" @click="editCat(null)">新增一级分类</el-button></template>
        <el-table :data="tree.filter((c) => c.id)" row-key="id" :tree-props="{ children: 'children' }" default-expand-all @row-contextmenu="categoryMenu">
          <el-table-column label="分类" min-width="200">
            <template #default="{ row }">{{ row.name }} <StatusPill v-if="row.builtin" text="内置" /></template>
          </el-table-column>
          <el-table-column label="文档数" width="90" align="right"><template #default="{ row }"><span class="jc-num">{{ row.count }}</span></template></el-table-column>
          <el-table-column label="审核人角色" min-width="220">
            <template #default="{ row }">{{ row.reviewer_roles ? (row.reviewer_roles.map(roleName).join('、') || '默认审核') : '' }}</template>
          </el-table-column>
          <el-table-column label="说明" prop="description" min-width="200" />
          <el-table-column label="操作" width="200">
            <template #default="{ row }">
              <el-button link type="primary" @click="editCat(row)">编辑</el-button>
              <el-button v-if="row.reviewer_roles" link type="primary" @click="editCat(null, row)">加子分类</el-button>
              <el-button v-if="!row.builtin" link type="danger" @click="removeCat(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </Panel>

      <EntryEditor v-if="entry" :entry="entry" :tree="tree" :meta="meta" :roles="myRoles"
        @close="entry = null" @saved="savedEntry" />

      <!-- 文档详情 -->
      <el-drawer v-model="drawer" :title="doc?.title" size="min(800px, 100vw)" destroy-on-close>
        <div v-if="doc" class="preview">
          <div class="info jc-small">
            <StatusPill :text="doc.status_name" :tone="STATUS_TONE[doc.status]" />
            <StatusPill :text="doc.subcategory ? `${doc.category} / ${doc.subcategory}` : doc.category" tone="brand" />
            <span class="jc-muted">{{ visText(doc) }}</span>
            <span class="jc-muted">版本 {{ doc.version || '—' }} · 更新 {{ date(doc.updated_at) }}</span>
            <span v-if="doc.uploader" class="jc-muted">上传人 {{ doc.uploader }}</span>
            <span v-if="doc.source === 'lexiang'" class="jc-warn">演示语料</span>
          </div>
          <div v-if="doc.tags?.length" class="jc-small mt-8"><span v-for="t in doc.tags" :key="t" class="tag">#{{ t }}</span></div>
          <p v-if="doc.summary" class="summary">{{ doc.summary }}</p>
          <el-alert v-if="doc.status === 'rejected' && doc.review_note" type="warning" :closable="false" class="mt-8"
            :title="`被驳回：${doc.review_note}`" :description="meta.import_review_enabled === false ? '请核对退回原因后更新文档' : '修改信息或上传新版本后会重新提交审核'" />
          <div class="actions">
            <el-button v-if="doc.can_write" type="primary" size="small" :icon="EditPen" @click="entry = doc">编辑与小聚整理</el-button>
            <el-button v-if="doc.file" size="small" @click="openFile(doc.file.url)">{{ doc.source === 'editor' ? '下载正文' : '下载原件' }}</el-button>
            <el-button v-if="doc.can_edit" size="small" @click="openEdit">修改信息</el-button>
            <el-button v-if="doc.can_new_version" size="small" :disabled="busy" @click="pickVersion">上传新版本</el-button>
            <el-button v-if="doc.can_review" size="small" type="primary" @click="doReview(true)">审核通过</el-button>
            <el-button v-if="doc.can_review" size="small" type="warning" @click="doReview(false)">驳回</el-button>
            <el-button v-if="doc.can_archive" size="small" @click="doArchive(true)">下架</el-button>
            <el-button v-if="doc.can_restore" size="small" @click="doArchive(false)">恢复发布</el-button>
            <el-button v-if="doc.can_delete" size="small" type="danger" plain @click="doDelete">删除</el-button>
          </div>
          <details v-if="doc.versions?.length > 1" class="versions jc-small">
            <summary>历史版本（{{ doc.versions.length }}）</summary>
            <div v-for="v in doc.versions" :key="v.id"><a @click="openFile(v.url)">v{{ v.version }} · {{ v.filename }}</a> <span class="jc-muted">{{ datetime(v.created_at) }}</span></div>
          </details>
          <div class="jc-divider" />
          <p v-if="!doc.chunks?.length" class="fulltext">{{ doc.content_text }}</p>
          <section v-for="c in doc.chunks" :key="c.id" :ref="(el) => (chunkEls[c.seq] = el)" class="chunk" :class="{ focus: c.seq === focusSeq }">
            <h4 v-if="c.heading && (c.seq === 0 || doc.chunks[c.seq - 1]?.heading !== c.heading)" class="jc-serif">{{ c.heading }}</h4>
            <p v-html="mark(c.text)" />
          </section>
        </div>
      </el-drawer>

      <el-dialog v-model="versionOpen" title="上传新版本" width="min(580px, 94vw)" destroy-on-close
        :show-close="!busy" :close-on-click-modal="!busy" :close-on-press-escape="!busy" @closed="versionFile = null">
        <p class="jc-small">目标文档 <b>{{ doc?.title }}</b> · 当前版本 {{ doc?.version }}</p>
        <p class="jc-muted jc-small">只选择这篇文档的后续版本。每次确认仅提交当前文件，已提交的版本会保留在历史记录中。</p>
        <UploadBox ref="versions" :accept="ACCEPT" :disabled="busy" title="选择后续版本"
          tip="支持 Word、PDF、PPT、Excel 和文本，单份不超过 50 MB" @change="f => versionFile = f" />
        <template #footer>
          <el-button :disabled="busy" @click="versionOpen = false">取消</el-button>
          <el-button type="primary" :loading="busy" :disabled="!versionFile || !doc?.can_new_version" @click="uploadVersion">
            确认上传当前版本
          </el-button>
        </template>
      </el-dialog>

      <!-- 上传 / 修改信息 -->
      <el-dialog v-model="formDlg" :title="editing ? '修改文档信息' : '上传文档到知识库'" width="min(620px, 94vw)" destroy-on-close
        :show-close="!busy" :close-on-click-modal="!busy" :close-on-press-escape="!busy" @close="closeUpload">
        <template v-if="!editing">
          <button type="button" role="switch" aria-label="AI 智能整理" :aria-checked="aiMode"
                  class="smart-choice" :disabled="busy" @click="toggleAi(!aiMode)">
            <el-icon><MagicStick /></el-icon>
            <span><b>AI 智能整理</b><small>{{ aiMode ? '提取标题、摘要和分类，逐份核对' : '按原文件名直接导入，无需填写信息' }}</small></span>
            <i class="toggle" aria-hidden="true" />
          </button>
          <div v-if="!aiMode" class="destination">
            <span>导入部门</span>
            <el-select v-model="destination" :disabled="busy" filterable placeholder="选择部门" aria-label="导入部门">
              <el-option v-for="d in departments" :key="d.code" :label="d.label" :value="d.code" />
            </el-select>
            <small v-if="!departments.length">暂无可用部门，请先核对所属部门。</small>
            <small v-else-if="category">{{ [category,subcategory].filter(Boolean).join(' / ') }}</small>
          </div>
          <UploadBox ref="uploader" data-audit-private :disabled="busy" :accept="ACCEPT" tip="支持 Word、PDF、PPT、Excel 和文本，单份不超过 50 MB" @change="onPick" />
          <template v-if="!aiMode">
            <p v-if="directStep" class="direct-progress" role="status">{{ directStep }}</p>
            <p v-if="directReceipt" class="direct-progress" role="status">{{ directReceipt }}</p>
            <div v-if="remainingErrors.length" class="upload-problem direct-failures" role="alert" data-audit-private>
              <b>未完成 {{ remainingErrors.length }} 份，文件已保留</b>
              <div v-for="(issue,i) in remainingErrors" :key="i">{{ issue.file.name }}　{{ issue.message }}</div>
            </div>
          </template>
          <div v-if="suggestion" class="jc-small jc-muted mt-8">读到正文 {{ suggestion.chars }} 字{{ suggestion.source === 'llm' ? '，标题、摘要、标签和分类由 AI 整理，请核对' : '' }}：{{ suggestion.preview.slice(0, 80) }}…</div>
        </template>
        <p v-if="reading" class="jc-muted" role="status">正在提取正文并匹配分类…</p>
        <div v-else-if="uploadProblem" class="upload-problem" role="alert" data-audit-private>
          <span>{{ uploadProblem }}</span>
          <el-button v-if="canRetryPreview" type="primary" plain size="small" @click="onPick(file)">重新读取</el-button>
        </div>
        <KbDocForm :disabled="busy" :allow-private="editing && doc?.visibility === 'private'" v-if="editing || suggestion" v-model="form" class="mt-16" :tree="tree" :meta="meta" :suggestion="suggestion" :roles="myRoles" />
        <template #footer>
          <el-button :disabled="busy" @click="formDlg = false">取消</el-button>
          <el-button v-if="!editing && !aiMode" type="primary" :loading="busy" :disabled="!directReady" @click="directImport">
            {{ uploader?.count > 1 ? '直接导入 ' + uploader.count + ' 份' : '直接导入' }}
          </el-button>
          <el-button v-else type="primary" :loading="busy" :disabled="!editing && !suggestion" @click="submitForm">{{ editing ? '保存' : uploader?.count > 1 ? '提交当前并核对下一份' : '提交' }}</el-button>
        </template>
      </el-dialog>

      <el-dialog v-model="catDlg" :title="catForm.id ? '编辑分类' : catForm.parent_id ? `新增「${catForm.parentName}」的子分类` : '新增一级分类'" width="min(480px, 94vw)">
        <el-form label-width="84px">
          <el-form-item label="名称" required><el-input v-model="catForm.name" :maxlength="catForm.parent_id || catForm.isSub ? 32 : 16" /></el-form-item>
          <template v-if="!catForm.parent_id && !catForm.isSub">
            <el-form-item label="说明"><el-input v-model="catForm.description" maxlength="255" /></el-form-item>
            <el-form-item label="审核人角色">
              <el-select v-model="catForm.reviewer_roles" multiple filterable placeholder="不选则按默认规则审核" style="width: 100%">
                <el-option v-for="r in meta.roles || []" :key="r.code" :label="`${r.name}（${r.code}）`" :value="r.code" />
              </el-select>
            </el-form-item>
          </template>
        </el-form>
        <template #footer>
          <el-button @click="catDlg = false">取消</el-button>
          <el-button type="primary" :loading="busy" @click="saveCat">保存</el-button>
        </template>
      </el-dialog>
    </div>
  </section>
</template>

<script setup>
import { deleteRecord, rowDeletion } from '@/composables/useRecordDeletion'
import { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, ref, resolveComponent } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import api, { openFile, sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'
import { date, datetime, filesize } from '@/utils/format'
import KbDocForm from '@/components/KbDocForm.vue'
import KnowledgeShare from '@/components/KnowledgeShare.vue'
import { Connection, Lock, MagicStick, CircleCheckFilled, Close, Download } from '@element-plus/icons-vue'
import { EditPen, Files, FolderOpened, Grid, List, Plus, Search, Upload } from '@element-plus/icons-vue'
import DocumentGallery from './kb/DocumentGallery.vue'
import EntryEditor from './kb/EntryEditor.vue'
import { departmentOptions, documentScope, validScope, grouped, groupColor } from './kb/library'

const ACCEPT = '.docx,.pdf,.pptx,.xlsx,.md,.markdown,.txt'
const STATUS_TONE = { published: 'up', pending: 'warn', rejected: 'down', archived: '' }
const TAB_TITLE = { mine: '我上传的文档', review: '待我审核', archived: '已下架文档' }

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const myRoles = computed(() => (auth.profile?.roles || []).map((r) => r.code))
const tab = ref('browse')
const meta = ref({})
const tree = ref([])
const q = ref('')
const lastQ = ref('')
const terms = ref([])
const category = ref(null)
const subcategory = ref(null)
const results = ref([])
const docs = ref([])
const searched = ref(false)
const loading = ref(false)
const loadingDocs = ref(false)
const drawer = ref(false)
const doc = ref(null)
const focusSeq = ref(null)
const chunkEls = {}
const busy = ref(false)
const modes = [
  { id: 'flow', label: '画廊' }, { id: 'strip', label: '分组', icon: Files },
  { id: 'grid', label: '网格', icon: Grid }, { id: 'list', label: '列表', icon: List },
]
const mode = ref('flow')
const department = ref('')
const totals = ref(new Map())
const loadError = ref(''), searchError = ref('')
const departments = computed(() => departmentOptions(meta.value).map(d => ({
  ...d, count: totals.value.get(d.code) || 0,
})).sort((a, b) => b.count - a.count))
const categories = computed(() => {
  const groups = grouped(docs.value, d => d.category)
  return tree.value.map(c => ({ ...c, count: groups.get(c.name)?.length || 0 })).sort((a, b) => b.count - a.count)
})
const children = computed(() => {
  const current = categories.value.find(c => c.name === category.value)
  if (!current) return []
  const groups = grouped(docs.value.filter(d => d.category === current.name), d => d.subcategory)
  return current.children?.map(c => ({ ...c, count: groups.get(c.name)?.length || 0 })) || []
})
const filteredDocs = computed(() => {
  const term = q.value.trim().toLowerCase()
  return docs.value.filter(d => (!category.value || d.category === category.value) &&
    (!subcategory.value || d.subcategory === subcategory.value) &&
    (!term || [d.title, d.summary, ...(d.tags || [])].some(s => s?.toLowerCase().includes(term))))
})
const entry = ref(null)
const isReviewer = computed(() => meta.value.can_manage || tree.value.some((c) => (c.reviewer_roles || []).some((r) => myRoles.value.includes(r))))
const scopeText = computed(() => [deptName(department.value), category.value, subcategory.value].filter(Boolean).map(v => ' · ' + v).join(''))
const roleName = (code) => meta.value.roles?.find((r) => r.code === code)?.name || code
const deptName = (code) => departments.value.find(d => d.code === code)?.label || ''
const visText = d => d.visibility === 'private' ? '个人文档' : (deptName(d.department_code) || d.department_name || '部门文档')
// 文档表格（浏览 / 我上传的 / 待审核 共用）
const DocTable = defineComponent({
  props: { rows: Array, showStatus: Boolean },
  emits: ['open'],
  setup(props, { emit }) {
    const ElTable = resolveComponent('el-table')
    const Col = resolveComponent('el-table-column')
    const Pill = resolveComponent('StatusPill')
    return () => h(ElTable, { data: props.rows, onRowClick: (row) => emit('open', row), onRowContextmenu: documentMenu }, () => [
      h(Col, { label: '文档', minWidth: 260 }, { default: ({ row }) => h('div', [h('a', { class: 't2' }, row.title),
        row.summary ? h('div', { class: 'jc-small jc-muted jc-ellipsis' }, row.summary) : null]) }),
      h(Col, { label: '分类', width: 170 }, { default: ({ row }) => h(Pill, { text: row.subcategory ? `${row.category} / ${row.subcategory}` : row.category }) }),
      props.showStatus ? h(Col, { label: '状态', width: 90 }, { default: ({ row }) => h(Pill, { text: row.status_name, tone: STATUS_TONE[row.status] }) }) : null,
      h(Col, { label: '所属部门', width: 145 }, { default: ({ row }) => visText(row) }),
      h(Col, { label: '上传人', width: 90 }, { default: ({ row }) => row.uploader || (row.source === 'lexiang' ? '演示' : '系统') }),
      h(Col, { label: '版本', prop: 'version', width: 70 }),
      h(Col, { label: '更新', width: 110 }, { default: ({ row }) => date(row.updated_at) }),
    ])
  },
})

const esc = (s = '') => s.replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch])
const snippet = html => String(html || '').replace(/<(?!\/?mark>)/g, '&lt;')
function mark(text) {
  const html = esc(text).replace(/\n/g, '<br/>')
  const ts = [...terms.value].filter((t) => t.length > 1).sort((a, b) => b.length - a.length)
  if (!ts.length) return html
  const re = new RegExp('(' + ts.map((t) => esc(t).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'gi')
  return html.replace(re, '<mark>$1</mark>')
}

let docsGeneration = 0, searchGeneration = 0, detailGeneration = 0
async function loadMeta() {
  ;[meta.value, tree.value] = await Promise.all([api.get('/kb/meta'), api.get('/kb/tree')])
  if (!departments.value.some(d => d.code === department.value)) department.value = ''
  if (!tree.value.some(c => c.name === category.value)) category.value = subcategory.value = null
}
async function loadDocs(recount = false) {
  const id = ++docsGeneration
  loadingDocs.value = true
  loadError.value = ''
  try {
    const scope = tab.value === 'browse' ? 'published' : tab.value
    const dept = scope === 'published' && department.value || undefined
    const [rows, all] = await Promise.all([
      api.get('/kb/docs', { scope, dept_code: dept }),
      recount && dept ? api.get('/kb/docs', { scope }) : null,
    ])
    if (id !== docsGeneration) return
    if (scope === 'published' && (!dept || all)) {
      const counts = new Map()
      for (const d of all || rows) counts.set(d.department_code, (counts.get(d.department_code) || 0) + 1)
      totals.value = counts
    }
    docs.value = dept ? rows.filter(row => row.department_code === dept) : rows
  } catch (error) {
    if (id === docsGeneration) { docs.value = []; loadError.value = error.message || '无法加载文档' }
  } finally { if (id === docsGeneration) loadingDocs.value = false }
}
async function runSearch(e) {
  if (e?.isComposing) return
  const text = q.value.trim()
  if (!text) return clearSearch()
  const id = ++searchGeneration
  lastQ.value = text
  results.value = []
  searchError.value = ''
  loading.value = searched.value = true
  try {
    const r = await api.get('/kb/search', { q: text, dept_code: department.value || undefined,
      category: category.value || undefined, subcategory: subcategory.value || undefined, limit: 50 })
    if (id !== searchGeneration) return
    results.value = r.items.map(item => {
      const row = docs.value.find(d => d.id === item.doc_id)
      return { ...item, id: item.doc_id, can_delete: row?.can_delete, department_name: item.department_name || row?.department_name }
    })
    terms.value = r.terms
  } catch (error) {
    if (id === searchGeneration) searchError.value = error.message || '检索失败，请稍后重试'
  } finally { if (id === searchGeneration) loading.value = false }
}
function resetSearch() {
  searchGeneration++
  searched.value = loading.value = false
  results.value = []
  terms.value = []
}
function clearSearch() { resetSearch(); q.value = '' }
function setMode(id) { if (searched.value) clearSearch(); mode.value = id }
function pick(c, s = null) {
  category.value = c
  subcategory.value = s
  if (searched.value) runSearch()
}
async function changeDepartment(code) {
  if (code === department.value) return
  department.value = code
  docs.value = []
  category.value = subcategory.value = null
  const previous = searched.value
  resetSearch()
  const revision = searchGeneration
  await loadDocs()
  if (previous && revision === searchGeneration) runSearch()
}
function chooseGroup(row) {
  changeDepartment(row.department_code || '')
  pick(row.category)
  setMode('grid')
}
function clearFilters() { clearSearch(); pick(null); changeDepartment('') }
const privateRows = ref([]), privateIssue = ref(''), downloading = ref(null)
let privateController
async function loadPrivate() {
  privateController?.abort()
  privateRows.value = []
  privateIssue.value = ''
  if (tab.value !== 'mine' || sessionChanged()) return
  const controller = new AbortController()
  privateController = controller
  try {
    const data = await api.get('/kb/direct/private', null, { signal:controller.signal, silent:true })
    if (!controller.signal.aborted && tab.value === 'mine' && !sessionChanged()) privateRows.value = data.items || []
  } catch (e) {
    if (!controller.signal.aborted && !e.staleSession) privateIssue.value = '本人原件列表暂时不可用。'
  }
}
async function downloadPrivate(row) {
  if (downloading.value !== null || tab.value !== 'mine' || !privateRows.value.includes(row) || sessionChanged()) return
  let target
  try { target = new URL(row.file?.url, location.origin) } catch { return ElMessage.warning('下载链接失效，请刷新') }
  if (target.origin !== location.origin || target.pathname !== '/api/v1/files/' + row.id + '/download') {
    return ElMessage.warning('下载链接失效，请刷新')
  }
  downloading.value = row.id
  try {
    await api.download(target.pathname.slice('/api/v1'.length) + target.search, null, row.file.filename)
  } catch { /* 由客户端处理鉴权及下载错误 */ }
  finally { downloading.value = null }
}
function onTab(t) {
  loadPrivate()
  docs.value = []
  docsGeneration++
  clearSearch()
  router.replace({ query: t === 'browse' ? {} : { tab: t } })
  if (t !== 'categories') loadDocs(true)
}
async function openDoc(id, seq = null) {
  const request = ++detailGeneration
  let result
  try { result = await api.get('/kb/docs/' + encodeURIComponent(id)) }
  catch { return }
  if (request !== detailGeneration) return
  doc.value = result
  focusSeq.value = seq
  drawer.value = true
  await nextTick()
  if (seq != null) setTimeout(() => {
    if (request === detailGeneration) chunkEls[seq]?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, 250)
}
async function refreshAfter(d) {
  if (d?.access_limited) { drawer.value = false; doc.value = null }
  else if (d) doc.value = d
  await loadMeta()
  if (tab.value !== 'categories') {
    await loadDocs(true)
    if (searched.value) runSearch()
  }
}
function selectedDepartment() {
  return department.value || (departments.value.length === 1 ? departments.value[0].code : '')
}
function newEntry() {
  entry.value = { department_code: selectedDepartment(), category: category.value, subcategory: subcategory.value }
}
async function savedEntry(d) {
  entry.value = null
  drawer.value = !d.access_limited
  ElMessage.success(d.status === 'published' ? '已保存并发布' : '已提交，等待审核')
  await refreshAfter(d)
}
// ---------------- 上传 / 修改 ----------------
const formDlg = ref(false)
const editing = ref(false)
const uploader = ref()
const file = ref(null)
const suggestion = ref(null), reading = ref(false)
const uploadProblem = ref(''), canRetryPreview = ref(false)
const uploadLimit = 50 * 1024 * 1024
const uploadConfig = { timeout: 270000, silent: true }
const aiMode = ref(false), destination = ref('')
const directStep = ref(''), directReceipt = ref(''), directIssues = ref([])
const remainingErrors = computed(() => directIssues.value.filter(r => uploader.value?.files.includes(r.file)))
const directReady = computed(() => !busy.value && uploader.value?.count && departments.value.some(d => d.code === destination.value))
let previewController = null, directController = null
function resetPreview() {
  previewController?.abort()
  previewController = null
  file.value = null
  reading.value = canRetryPreview.value = false
  suggestion.value = null
  uploadProblem.value = ''
}
function closeUpload() {
  resetPreview()
  directController?.abort()
  directController = null
  directIssues.value = []
  directStep.value = ''
}
onBeforeUnmount(() => {
  closeUpload()
  privateController?.abort()
})
function toggleAi(value) {
  if (busy.value || editing.value) return
  if (!value && suggestion.value && form.value.visible_depts?.[0]) destination.value = form.value.visible_depts[0]
  aiMode.value = value
  onPick(uploader.value?.current)
}
async function directImport() {
  if (!directReady.value || !formDlg.value || aiMode.value || editing.value || sessionChanged()) return
  const files = [...uploader.value.files]
  const body = { department_code:destination.value }
  if (category.value) {
    body.category = category.value
    if (subcategory.value) body.subcategory = subcategory.value
  }
  const actor = auth.profile?.id, epoch = auth.sessionEpoch, revision = auth.profile?.permission_revision
  const controller = new AbortController()
  directController = controller
  uploadProblem.value = ''
  const valid = () => !controller.signal.aborted && formDlg.value && !sessionChanged() &&
    actor === auth.profile?.id && epoch === auth.sessionEpoch && revision === auth.profile?.permission_revision
  busy.value = true
  directReceipt.value = ''
  directIssues.value = []
  const counts = { published:0, pending:0, private:0, duplicate:0 }
  const labels = { published:'已发布', pending:'待审核', private:'仅本人可见', duplicate:'重复' }
  let privateReason = ''
  try {
    for (const [i, current] of files.entries()) {
      if (!valid()) return
      directStep.value = '正在导入 ' + (i + 1) + ' / ' + files.length
      if (current.size > uploadLimit) {
        directIssues.value.push({file:current,message:'文件超过 50 MB，请移除后拆分。'})
        continue
      }
      try {
        const receipt = await api.upload('/kb/direct', current, body, { ...uploadConfig, signal:controller.signal })
        if (!valid()) return
        if (!receipt?.id || (receipt.duplicate !== true && !['published','pending','private'].includes(receipt.status))) {
          throw new Error('未收到完整回执，请先在“我上传的文档”核对。')
        }
        counts[receipt.duplicate === true ? 'duplicate' : receipt.status]++
        if (files.length === 1 && receipt.status === 'private') {
          privateReason = receipt.duplicate ? '这份原件已保存在本人资料中。' :
            receipt.reason === 'sensitive' ? '疑似含敏感信息，已保留原件。' :
            receipt.reason === 'unreadable' ? '未提取到可核对的正文，已保留原件。' : ''
        }
        // 只移除拿到持久化回执的对象，同名文件不会互相覆盖。
        uploader.value.files = uploader.value.files.filter(f => f !== current)
        file.value = uploader.value.current
      } catch (e) {
        if (!valid() || e.staleSession) return
        if (e.code === 40301 || /权限|无权/.test(e.message || '')) {
          uploadProblem.value = '当前部门或权限已变化，已停止后续上传，请刷新后核对。'
          break
        }
        const reason = e.message?.includes('超时') ? '导入超时，请先在“我上传的文档”核对结果。' : (e.message || '未完成，请重试。')
        directIssues.value.push({ file:current, message:reason })
      }
    }
    if (!valid()) return
    directStep.value = ''
    directReceipt.value = Object.entries(counts).filter(([,n]) => n).map(([key,n]) => labels[key] + ' ' + n + ' 份').join(' · ')
    if (privateReason) directReceipt.value += ' · ' + privateReason
    if (!uploader.value.count) formDlg.value = false
    if (directReceipt.value) {
      if (tab.value === 'mine') loadPrivate()
      try { await refreshAfter() } catch { /* 已收到的回执与列表刷新失败分开处理 */ }
    }
  } finally {
    if (directController === controller) directController = null
    busy.value = false
  }
}
const blank = () => ({ title: '', category: '', subcategory: '', tags: [], summary: '',
  visibility: 'dept', visible_depts: selectedDepartment() ? [selectedDepartment()] : [], visible_roles: [] })
const form = ref(blank())
function openUpload(cat = null, sub = null) {
  closeUpload()
  aiMode.value = false
  directReceipt.value = ''
  destination.value = selectedDepartment() || (departments.value.some(d => d.code === auth.profile?.dept_code) ? auth.profile.dept_code : '')
  editing.value = false
  form.value = { ...blank(), category: cat || '', subcategory: sub || '' }
  formDlg.value = true
}
async function onPick(f) {
  resetPreview()
  if (!f) return
  file.value = f
  if (!aiMode.value) return
  if (f.size > uploadLimit) {
    uploadProblem.value = '文件超过 50 MB，请拆分后重新选择。'
    return
  }
  const controller = new AbortController()
  previewController = controller
  reading.value = true
  let s
  try {
    s = await api.upload('/kb/suggest', f, {}, { ...uploadConfig, signal:controller.signal })
  } catch (e) {
    if (controller.signal.aborted || e.staleSession || !formDlg.value || editing.value) return
    if (e.message?.includes('员工个人信息')) {
      uploadProblem.value = '发现疑似个人档案或证件信息，请将资料脱敏后重新选择。'
    } else {
      canRetryPreview.value = true
      uploadProblem.value = e.message?.includes('超时') ? '读取超时，文件已保留，可直接重试。' :
        (e.message || '预读未完成，请重新读取或更换文件。')
    }
    return
  } finally {
    if (previewController === controller) {
      previewController = null
      reading.value = false
    }
  }
  if (controller.signal.aborted || file.value !== f || !formDlg.value || editing.value || !aiMode.value) return
  form.value = { ...blank(), category: category.value || '', subcategory: subcategory.value || '' }
  if (destination.value) form.value.visible_depts = [destination.value]
  suggestion.value = s
  form.value.title = s.title
  if (!form.value.summary && s.summary) form.value.summary = s.summary
  if (!form.value.tags.length && s.tags?.length) form.value.tags = [...s.tags]
  if (!form.value.category && s.category) {
    form.value.category = s.category
    form.value.subcategory = s.subcategory || ''
  }
}
function openEdit() {
  closeUpload()
  editing.value = true
  const d = doc.value
  form.value = { title: d.title, category: d.category, subcategory: d.subcategory || '', tags: [...d.tags], summary: d.summary || '',
    ...documentScope(meta.value, d.visibility === 'private' ? d : { visible_depts: [d.department_code] }) }
  formDlg.value = true
}
async function submitForm() {
  if (busy.value || (!editing.value && (!aiMode.value || !file.value || !suggestion.value))) return
  if (!validScope(meta.value, form.value)) return ElMessage.warning('请选择所属部门')
  if (!form.value.category) return ElMessage.warning('请选择分类')
  busy.value = true
  try {
    let d
    if (editing.value) {
      d = await api.put(`/kb/docs/${doc.value.id}`, form.value)
    } else {
      const f = form.value
      uploadProblem.value = ''
      try {
        d = await api.upload('/kb/docs', file.value, { ...f, tags: f.tags.join(','), visible_depts: f.visible_depts.join(','), visible_roles: f.visible_roles.join(',') }, uploadConfig)
      } catch (e) {
        if (e.data?.doc_id) {
          if (uploader.value?.count > 1) {
            ElMessage.warning(e.message + '。请移除重复文件后继续核对。')
            return
          }
          ElMessage.warning(e.message)
          formDlg.value = false
          return openDoc(e.data.doc_id)
        }
        if (!e.staleSession) uploadProblem.value = e.message?.includes('超时')
          ? '提交超时，文件和表单已保留。请先到「我上传的文档」检查提交结果。'
          : (e.message || '提交未完成，请核对后重试。')
        return
      }
      if (uploader.value?.advance()) {
        ElMessage.success(d.status === 'published' ? '当前文档已发布，请核对下一份' : '当前文档已送审，请核对下一份')
        await refreshAfter()
        return
      }
      drawer.value = true
    }
    formDlg.value = false
    ElMessage.success(d.status === 'published' ? '已发布到知识库' : '已提交，等待分类审核人审核')
    await refreshAfter(d)
  } finally { busy.value = false }
}
const versions = ref()
const versionOpen = ref(false), versionFile = ref(null)
let versionTarget
function pickVersion() {
  if (!doc.value?.can_new_version || busy.value) return
  versionTarget = doc.value.id
  versionFile.value = null
  versionOpen.value = true
}
async function uploadVersion() {
  if (!versionFile.value || busy.value || !doc.value?.can_new_version || versionTarget !== doc.value.id) return
  busy.value = true
  try {
    const current = await api.get('/kb/docs/' + versionTarget)
    if (!current.can_new_version || versionTarget !== doc.value.id || current.revision !== doc.value.revision) {
      doc.value = current
      ElMessage.warning('文档已变化，请核对当前版本后再上传')
      return
    }
    const d = await api.upload('/kb/docs/' + versionTarget + '/version', versionFile.value, {}, { timeout: uploadConfig.timeout })
    const more = versions.value?.advance()
    if (!more || !d.can_new_version) versionOpen.value = false
    ElMessage.success(d.status === 'published' ? '已更新为 ' + d.version : d.version + ' 已提交审核')
    await refreshAfter(d)
  } finally { busy.value = false }
}

// ---------------- 审核 / 下架 / 删除 ----------------
async function doReview(approve) {
  let note = ''
  if (!approve) {
    const r = await ElMessageBox.prompt('请写明驳回原因，上传人会收到通知', '驳回', { inputValidator: (v) => !!v?.trim() || '请填写原因' })
    note = r.value
  }
  await refreshAfter(await api.post(`/kb/docs/${doc.value.id}/review`, { approve, note }))
  ElMessage.success(approve ? '已发布' : '已驳回')
}
async function doArchive(archived) {
  if (archived) await ElMessageBox.confirm('下架后同事将检索不到这篇文档，审核人可以恢复。确定下架？', '下架', { type: 'warning' })
  await refreshAfter(await api.post(`/kb/docs/${doc.value.id}/archive`, { archived }))
  ElMessage.success(archived ? '已下架' : '已恢复发布')
}
const documentRemoval = row => row?.can_delete && {
    endpoint: `/kb/docs/${row.id}`, name: row.title, title: '删除文档',
    onDeleted: () => { drawer.value = false; return refreshAfter() },
}
const documentMenu = rowDeletion(documentRemoval)
const doDelete = () => deleteRecord(documentRemoval(doc.value))

// ---------------- 分类管理 ----------------
const catDlg = ref(false)
const catForm = ref({})
function editCat(row, parent = null) {
  if (row) catForm.value = { id: row.id, name: row.name, description: row.description || '', reviewer_roles: row.reviewer_roles ? [...row.reviewer_roles] : null, isSub: !row.reviewer_roles }
  else catForm.value = { name: '', description: '', reviewer_roles: [], parent_id: parent?.id || null, parentName: parent?.name }
  catDlg.value = true
}
async function saveCat() {
  const f = catForm.value
  if (!f.name?.trim()) return ElMessage.warning('请填写名称')
  busy.value = true
  try {
    const body = { name: f.name.trim(), description: f.isSub ? undefined : f.description, reviewer_roles: f.isSub || f.parent_id ? undefined : f.reviewer_roles }
    if (f.id) await api.put(`/kb/categories/${f.id}`, body)
    else await api.post('/kb/categories', { ...body, parent_id: f.parent_id })
    catDlg.value = false
    ElMessage.success('已保存')
    await refreshAfter()
  } finally { busy.value = false }
}
const categoryRemoval = row => !row.builtin && {
  endpoint: `/kb/categories/${row.id}`, name: row.name, title: '删除分类', onDeleted: loadMeta,
}
const categoryMenu = rowDeletion(categoryRemoval)
const removeCat = row => deleteRecord(categoryRemoval(row))

async function reload(initial = false) {
  loadingDocs.value = true
  try {
    await loadMeta()
    if (initial) {
      const query = route.query
      if (query.tab === 'mine' || (isReviewer.value && ['review', 'archived'].includes(query.tab)) ||
        (meta.value.can_manage && query.tab === 'categories')) tab.value = query.tab
      if (departments.value.some(d => d.code === query.dept_code)) department.value = query.dept_code
      if (query.category) pick(String(query.category), query.subcategory ? String(query.subcategory) : null)
      if (query.q) q.value = String(query.q)
      if (query.doc) openDoc(query.doc)
      if (tab.value === 'mine') loadPrivate()
    }
    if (tab.value !== 'categories') await loadDocs(true)
    if (tab.value === 'browse' && initial && q.value) runSearch()
  } catch (error) { loadError.value = error.message || '加载失败' }
  finally { loadingDocs.value = false }
}
onMounted(() => reload(true))
</script>

<style scoped>
.smart-choice, .destination, .import-receipt, .private-item, .private-area h3 { display:flex; align-items:center; gap:10px; }
.smart-choice { width:100%; cursor:pointer; text-align:left; font:inherit; margin:0 0 16px; border:1px solid #e0e6ef; border-radius:12px; padding:12px 14px; color:#29354b; background:#f8fafc; }
.smart-choice[aria-checked=true] { background:#f1f5ff; border-color:#c9d9f7; }
.smart-choice>span, .private-item>span, .import-receipt span { flex:1; min-width:0; overflow-wrap:anywhere; }
.smart-choice>.el-icon { color:var(--jc-brand); font-size:18px; border-radius:9px; background:#e9effb; width:34px; height:34px; flex:none; }
.smart-choice small, .private-area small { display:block; color:#697891; font-weight:400; font-size:12px; line-height:1.5; margin-top:2px; }
.smart-choice .toggle { display:block; padding:3px; border-radius:16px; background:#b8c2d1; width:42px; height:24px; flex:none; box-sizing:border-box; }
.smart-choice .toggle::before { display:block; content:""; width:18px; height:18px; border-radius:50%; background:#fff; box-shadow:0 1px 3px #263f6930; }
.smart-choice[aria-checked=true] .toggle { background:var(--jc-brand); }
.smart-choice[aria-checked=true] .toggle::before { transform:translateX(18px); }
.smart-choice:focus-visible { outline:2px solid var(--jc-brand); outline-offset:2px; }
.smart-choice:disabled { cursor:default; opacity:.7; }
@media(prefers-reduced-motion:no-preference) { .smart-choice .toggle::before { transition:transform 150ms; } }
.destination { flex-wrap:wrap; margin-bottom:14px; }
.destination .el-select { flex:1 1 160px; min-width:0; }
.destination small { color:#62738b; overflow-wrap:anywhere; }
.direct-progress { color:var(--jc-brand); font-size:13px; line-height:1.6; margin:10px 0 0; }
.upload-problem.direct-failures { display:block; max-height:148px; overflow:auto; overflow-wrap:anywhere; }
.import-receipt { padding:10px 13px; margin:12px 0 16px; color:#166545; border:1px solid #cfeadd; background:#eff9f4; border-radius:11px; font-size:13px; }
.dismiss { display:grid; place-items:center; width:28px; height:28px; border:0; background:none; cursor:pointer; color:inherit; }
.private-area { margin-bottom:18px; background:#fff; padding:16px; border:1px solid var(--jc-line); border-radius:14px; }
.private-area h3 { margin:0 0 10px; font-size:15px; }
.private-item { padding:11px 0; border-top:1px solid var(--jc-line-2); font-size:14px; }
.private-item b { font-weight:500; }
@media(max-width:480px) {
  .smart-choice { gap:8px; padding:10px; }
  .destination { font-size:13px; }
  .import-receipt { gap:6px; flex-wrap:wrap; }
}

.upload-problem { display:flex; align-items:center; flex-wrap:wrap; gap:8px 14px; margin-top:12px; padding:10px 12px; color:#864316; border:1px solid #efdbc3; background:#fff9f1; border-radius:10px; font-size:13px; line-height:1.6; }
.upload-problem > span { flex:1 1 190px; overflow-wrap:anywhere; }
.kb-page {
  --jc-line: #dde1e7; --jc-line-2: #ebedf1; --jc-surface-2: #f5f7f9;
  background: #f8f9fb; min-height: calc(100dvh - var(--jc-header-h)); color: #1d2939;
}
.jc-page { container-type: inline-size; }
.titlebar, .tools, .search, .modes, .modes button, .filters, .rail, .rail div, .rail button, .create {
  display: flex; align-items: center; gap: 10px;
}
.titlebar { margin-bottom: 14px; flex-wrap: wrap; }
.titlebar h1 { font-size: 24px; letter-spacing: .02em; line-height: 1.35; margin: 0; }
.total, .result-count, .filters button { font-size: 13px; color: #647187; }
.create { margin-left: auto; flex-wrap: wrap; }
.create .share-entry { color:var(--jc-brand); border-color:#c9d4ed; background:#f2f5fd; }
.create .el-button { margin: 0; border-radius: 9px; height: 36px; }
.kb-page :deep(.el-tabs__nav-wrap::after) { height: 1px; background: var(--jc-line); }
.tools { justify-content: space-between; padding-top: 2px; gap: 14px; }
.search, .modes {
  background: #fff; border: 1px solid #dfe3e9; box-shadow: 0 1px 2px #25395508, 0 4px 13px #25395506;
  border-radius: 11px; padding: 4px; min-height: 42px;
}
.search { color: #778393; flex: 1; max-width: 490px; min-width: 0; padding-left: 14px; }
.search:focus-within { box-shadow: 0 0 0 3px #3770be1e; border-color: #91aacd; }
.search input { background: transparent; min-width: 0; flex: 1; border: 0; outline: none; color: #1c2738; font-size: 14px; }
.search input::placeholder { color: #8490a1; }
.search button, .modes button, .rail button, .filters button, .hit .t {
  border: 0; background: transparent; font: inherit; cursor: pointer; padding: 0;
}
.search button { color: #32496f; padding: 4px 12px; border-left: 1px solid var(--jc-line); font-size: 13px; flex: none; }
.modes { gap: 3px; background: #f0f2f5; }
.modes button { flex: 1; justify-content: center; gap: 6px; padding: 7px 12px; color: #566579; border-radius: 7px; font-size: 13px; }
.modes button .el-icon { font-size: 17px; }
.modes button span { white-space: nowrap; }
.modes button:hover, .rail button:hover { background: #fff9; }
.modes button[aria-pressed=true] { color: #2053ad; background: #fff; box-shadow: 0 1px 4px #162c4d22; }
.filters { margin: 15px 0; flex-wrap: wrap; gap: 9px; }
.filters .el-select { width: min(175px,30%); }
.filters .el-select:first-child { width: min(250px,35%); }
.filters :deep(.el-select__placeholder), .filters :deep(.el-select__caret) { color: #394963; }
.filters :deep(.el-select__wrapper) { background: #fff; box-shadow: 0 0 0 1px #dee3ea; min-height: 34px; border-radius: 8px; padding: 0 10px; }
.filters :deep(.el-select__wrapper:hover), .filters :deep(.el-select__wrapper.is-focused) { background: #eef0f4; }
.filters button { color: #24509d; font-size: 13px; }
.result-count { margin-left: auto; white-space: nowrap; }
.browse { min-height: 252px; background: #f1f3f6; border-radius: 17px; border: 1px solid #e6e9ee; overflow: hidden; }
.no-docs { display: grid; gap: 18px; justify-items: center; padding: 64px 16px; }
.no-docs .el-icon { font-size: 38px; color: #7287af; }
.no-docs h3 { font-size: 16px; font-weight: 500; margin: 0; }
.groups { padding: 12px 4px; }
.rail strong { flex: none; font-weight: 550; color: #616f80; font-size: 13px; }
.rail div { flex: 1; min-width: 0; overflow-x: auto; scrollbar-width: thin; gap: 5px; padding: 6px 2px; }
.rail button { flex: none; padding: 7px 11px; border-radius: 20px; font-size: 13px; color: #303b4b; gap: 7px; }
.rail button[aria-pressed=true] { background: #fff; color: #174b97; box-shadow: 0 1px 5px #2739561c; }
.rail i { width: 8px; height: 8px; border-radius: 50%; }
.rail em { color: #687588; font-size: 12px; font-style: normal; }
.fulltext { white-space: pre-wrap; }
.preview, .hit { overflow-wrap: anywhere; }
@container (max-width: 398px) {
  .create { margin-left:0; width:100%; }
  .create .el-button { flex:1 1 auto; padding-inline:4px!important; }
  .create :deep(.el-button .el-icon) { display:none; }
  .create :deep(.el-button span) { margin-left:0; }
}
@container (max-width: 870px) {
  .modes button { padding: 7px 10px; }
  .modes button span { display: none; }
}
@container (max-width: 580px) {
  .tools { flex-wrap: wrap; gap: 10px; }
  .search, .modes { flex: auto; width: 100%; max-width: none; }
  .search input { font-size: 13px; }
  .modes button { padding: 7px 0; }
  .modes button span { display: inline; font-size: 12px; }
  .titlebar h1 { font-size: 20px; }
  .total { display: none; }
  .create { gap: 6px; }
  .create .el-button { padding: 5px 9px; font-size: 12px; }
  .filters { margin: 11px 0; }
  .filters .el-select { width: 33%; }
  .filters .el-select:first-child { width: 41%; }
  .filters :deep(.el-select__wrapper) { padding: 0 8px; font-size: 13px; min-height: 40px; }
  .filters { gap: 8px; }
  .rail button, .modes button, .create .el-button, .filters button { min-height: 39px; }
  .result-count { margin-left: auto; }
  .rail div { scrollbar-width: none; }
  .groups { padding-inline: 0; }
  .browse { border-radius: 13px; }
}
.hit { padding: 14px 0; border-bottom: 1px solid var(--jc-line-2); }
.hit:first-child { padding-top: 0; }
.hit:last-child { border-bottom: 0; }
.t { font-size: 15px; font-weight: 600; cursor: pointer; color: var(--jc-ink); }
.t:hover { color: var(--jc-brand); }
:deep(.t2) { color: var(--jc-ink); cursor: pointer; }
.meta-row { display: flex; gap: 10px; align-items: center; margin: 6px 0; flex-wrap: wrap; }
.tag { color: var(--jc-ink-3, var(--jc-muted)); margin-right: 8px; }
.snip { margin: 6px 0 8px; line-height: 1.75; color: var(--jc-ink-2); }
.empty { padding: 32px 0; text-align: center; }
.empty a { cursor: pointer; }
.preview { line-height: 1.85; }
.info { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.summary { margin: 10px 0 0; color: var(--jc-ink-2); }
.actions { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 14px; }
.actions .el-button + .el-button { margin-left: 0; }
.versions { margin-top: 12px; }
.versions summary { cursor: pointer; color: var(--jc-ink-2); }
.versions a { cursor: pointer; }
.chunk { padding: 6px 10px; border-left: 2px solid transparent; border-radius: 0 4px 4px 0; }
.chunk.focus { border-left-color: var(--jc-c2); background: var(--jc-surface-2); }
.chunk h4 { margin: 14px 0 6px; font-size: 15px; }
.chunk p { margin: 0; color: var(--jc-ink-2); }
</style>
