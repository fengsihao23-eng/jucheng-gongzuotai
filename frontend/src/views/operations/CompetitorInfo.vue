<template>
  <section v-loading="loading && !data" aria-label="对手信息">
    <div class="competitor-toolbar">
      <el-button v-if="data?.can_edit" type="primary" @click="openEditor()">添加对手</el-button>
    </div>
    <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon>
      <el-button link type="primary" @click="load()">重试</el-button>
    </el-alert>
    <div v-else-if="data?.items.length" class="competitors">
      <article v-for="row in data.items" :key="row.id" v-record-delete="competitorRemoval(row)" class="competitor">
        <div class="competitor-heading">
          <h3>{{ row.name }}</h3>
          <el-button v-if="data.can_edit" type="primary" link :aria-label="`编辑对手 ${row.name}`" @click="openEditor(row)">编辑</el-button>
        </div>
        <dl v-if="row.school_name || row.signed_on || row.expires_on || row.latest_update || row.details || row.response">
          <template v-if="row.school_name">
            <dt>学校名</dt><dd>{{ row.school_name }}</dd>
          </template>
          <template v-if="row.signed_on">
            <dt>签订合同时间</dt><dd>{{ row.signed_on }}</dd>
          </template>
          <template v-if="row.expires_on">
            <dt>到期时间</dt><dd>{{ row.expires_on }}</dd>
          </template>
          <template v-if="row.latest_update">
            <dt>最新动态</dt><dd>{{ row.latest_update }}</dd>
          </template>
          <template v-if="row.details">
            <dt>对手情况</dt><dd>{{ row.details }}</dd>
          </template>
          <template v-if="row.response">
            <dt>应对计划</dt><dd>{{ row.response }}</dd>
          </template>
        </dl>
        <p class="jc-small jc-muted">{{ row.editor_name }} · 更新于 {{ datetime(row.updated_at) }}</p>
      </article>
    </div>
    <el-empty v-else-if="data" description="暂无对手信息" :image-size="64" />

    <CompetitorEditor v-model="editorOpen" :record="editing" :saving="saving" @save="save" />
  </section>
</template>

<script setup>
import { recordRemoval } from '@/composables/useRecordDeletion'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import CompetitorEditor from '@/components/CompetitorEditor.vue'
import { AUTO_REFRESH_MS, announceBusinessChange, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime } from '@/utils/format'

const props = defineProps({ projectId: { type: Number, required: true }, active: Boolean })
const competitorRemoval = row => data.value?.can_delete &&
  recordRemoval('operation-competitor', row.id, row.name, () => load(), { title: '删除对手信息' })
const endpoint = computed(() => `/operations/${props.projectId}/competitors`)
const data = ref(null)
const loading = ref(false)
const error = ref('')
let version = 0

async function load(quiet = false) {
  const current = ++version
  if (!quiet) loading.value = true
  try {
    const result = await api.get(endpoint.value, {}, { silent: true })
    if (current === version) {
      data.value = result
      error.value = ''
    }
  } catch (err) {
    if (current === version && (!quiet || [40101, 40301, 40401].includes(err.code))) {
      data.value = null
      error.value = err.message || '读取对手信息失败，请重试。'
    }
  } finally {
    if (current === version) loading.value = false
  }
}

const editorOpen = ref(false)
const editing = ref(null)
const saving = ref(false)

function openEditor(row = null) {
  editing.value = row ? { ...row, competitor_name: row.name } : null
  editorOpen.value = true
}

async function save({ competitor_name: name, ...fields }) {
  if (saving.value) return
  saving.value = true
  try {
    const row = editing.value
    if (row) await api.put(`${endpoint.value}/${row.id}`, { ...fields, name, expected_revision: row.revision })
    else await api.post(endpoint.value, { ...fields, name })
    editorOpen.value = false
    ElMessage.success('对手信息已保存')
    load()
    announceBusinessChange()
  } catch {
    // The API client shows the error and keeps the form available for correction.
  } finally {
    saving.value = false
  }
}

watch(() => props.active, active => { if (active) load() }, { immediate: true })
useBusinessRefresh(() => load(true), { interval: AUTO_REFRESH_MS, enabled: () => props.active && !loading.value && !editorOpen.value })
onBeforeUnmount(() => { version++ })
</script>

<style scoped>
.competitor-toolbar { display: flex; justify-content: flex-end; margin-bottom: 12px; }
.competitor-toolbar:empty { display: none; }
.competitors { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 14px; }
.competitor { min-width: 0; padding: 15px 17px; border: 1px solid var(--jc-line); border-radius: 8px; }
.competitor-heading { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
.competitor-heading h3 { margin: 0; font-size: 16px; overflow-wrap: anywhere; }
.competitor dl { margin: 12px 0; }
.competitor dt { font-weight: 600; color: var(--jc-ink-2); }
.competitor dd { margin: 4px 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; }
.competitor p { margin: 12px 0 0; }
</style>
