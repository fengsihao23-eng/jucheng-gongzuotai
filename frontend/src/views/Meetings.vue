<template>
  <div class="jc-page meetings-page">
    <PageHeader eyebrow="公共 · 会议" title="共享会议库" desc="录音、转写、摘要和行动项统一保存在工作台，按公司、部门或指定成员共享。">
      <el-button type="primary" @click="openCreate">新建会议</el-button>
    </PageHeader>
    <div class="meeting-grid">
      <Panel class="meeting-list" :loading="loading">
        <div class="list-toolbar"><el-input v-model="query" clearable placeholder="搜索会议标题或摘要" @keyup.enter="load" /><el-button @click="load">刷新</el-button></div>
        <el-empty v-if="!rows.length && !loading" description="还没有共享会议" />
        <button v-for="row in rows" :key="row.id" type="button" class="meeting-row" :class="{ active: selected?.id === row.id }" @click="open(row)" @contextmenu="meetingMenu($event, row)">
          <span class="meeting-row-top"><strong>{{ row.title }}</strong><el-tag size="small" :type="row.visibility === 'company' ? 'success' : 'info'">{{ visibilityLabel(row.visibility) }}</el-tag></span>
          <span class="jc-small jc-muted">{{ row.started_at ? new Date(row.started_at).toLocaleString('zh-CN') : '时间待补充' }} · {{ sourceLabel(row.source) }}</span>
          <span class="meeting-snippet">{{ row.summary || row.transcript?.slice(0, 100) || '尚未填写摘要' }}</span>
        </button>
      </Panel>
      <Panel v-if="selected" class="meeting-detail">
        <div class="detail-head"><div><div class="eyebrow">{{ sourceLabel(selected.source) }} · {{ visibilityLabel(selected.visibility) }}</div><h2>{{ selected.title }}</h2></div><el-button type="primary" :loading="analyzing" @click="analyze">AI 整理会议</el-button><el-button v-if="selected.audio" link type="primary" @click="openFile(selected.audio.url)">打开录音</el-button></div>
        <el-tabs v-model="tab">
          <el-tab-pane label="摘要" name="summary"><p class="body-text">{{ selected.summary || '暂无摘要' }}</p><h3>行动项</h3><el-empty v-if="!selected.action_items?.length" description="暂无行动项" :image-size="50" /><ul v-else class="action-list"><li v-for="(item, index) in selected.action_items" :key="index"><b>{{ item.title || item.content || item.text }}</b><span>{{ [item.owner, item.due_date].filter(Boolean).join(' · ') }}</span></li></ul></el-tab-pane>
          <el-tab-pane label="转写" name="transcript"><pre class="transcript">{{ selected.transcript || selected.metadata?.transcription?.message || '暂无转写' }}</pre></el-tab-pane>
        </el-tabs>
      </Panel>
      <Panel v-else class="meeting-empty"><el-empty description="选择左侧会议查看详情" /></Panel>
    </div>
    <el-dialog v-model="createOpen" title="新建共享会议" width="min(680px, 94vw)" destroy-on-close>
      <el-form label-position="top"><el-form-item label="会议标题" required><el-input v-model="form.title" maxlength="200" /></el-form-item><div class="two"><el-form-item label="共享范围"><el-select v-model="form.visibility"><el-option label="全公司" value="company" /><el-option label="部门" value="department" /><el-option label="指定成员" value="selected" /></el-select></el-form-item><el-form-item label="会议时间"><el-date-picker v-model="form.started_at" type="datetime" value-format="YYYY-MM-DDTHH:mm:ss" /></el-form-item></div><el-form-item v-if="form.visibility === 'department'" label="共享部门"><el-select v-model="form.department_ids" multiple filterable style="width:100%"><el-option v-for="item in departments" :key="item.id" :value="item.id" :label="item.name" /></el-select></el-form-item><el-form-item v-if="form.visibility === 'selected'" label="共享成员"><el-select v-model="form.member_ids" multiple filterable style="width:100%"><el-option v-for="item in users" :key="item.id" :value="item.id" :label="item.name + (item.department ? ` · ${item.department}` : '')" /></el-select></el-form-item><el-form-item label="会议摘要"><el-input v-model="form.summary" type="textarea" :rows="5" maxlength="100000" /></el-form-item><el-form-item label="转写正文"><el-input v-model="form.transcript" type="textarea" :rows="7" maxlength="500000" /></el-form-item><el-form-item label="会议录音"><div class="record-controls"><el-button type="danger" @click="toggleRecording">{{ recording ? '停止录音' : '开始录音' }}</el-button><span v-if="recording" class="jc-down">录音中，请保持页面开启</span></div><input type="file" accept="audio/*,video/*" @change="audio = $event.target.files?.[0] || null" /><p class="jc-small jc-muted">可直接在工作台录音，也可上传录音文件。保存后服务器自动转写，完成后再点 AI 整理会议。</p></el-form-item></el-form>
      <template #footer><el-button @click="createOpen=false">取消</el-button><el-button type="primary" :loading="saving" @click="save">保存会议</el-button></template>
    </el-dialog>
  </div>
</template>
<script setup>
import { onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import api, { openFile } from '@/api/client'
import { deleteMenu, recordRemoval } from '@/composables/useRecordDeletion'
const rows = ref([]), selected = ref(null), loading = ref(false), query = ref(''), createOpen = ref(false), saving = ref(false), analyzing = ref(false), recording = ref(false), audio = ref(null), tab = ref('summary'), departments = ref([]), users = ref([])
let recorder = null, chunks = []
const form = reactive({ title: '', started_at: null, visibility: 'company', department_ids: [], member_ids: [], summary: '', transcript: '' })
const visibilityLabel = value => ({ company: '全公司', department: '部门', selected: '指定成员' }[value] || value)
const sourceLabel = value => ({ workbench: '工作台', anarlog_local: 'Anarlog 本机', wecom: '企业微信' }[value] || value)
async function load() { loading.value = true; try { const r = await api.get('/meetings', { q: query.value }); rows.value = r.items || []; if (!selected.value && rows.value[0]) open(rows.value[0]) } finally { loading.value = false } }
function open(row) { selected.value = row; tab.value = 'summary' }
function openCreate() { Object.assign(form, { title: '', started_at: null, visibility: 'company', department_ids: [], member_ids: [], summary: '', transcript: '' }); audio.value = null; createOpen.value = true }
async function analyze() { if (!selected.value || analyzing.value) return; analyzing.value = true; try { selected.value = await api.post(`/meetings/${selected.value.id}/analyze`); await load() } finally { analyzing.value = false } }
async function toggleRecording() {
  if (recording.value) { recorder?.stop(); return }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  chunks = []; recorder = new MediaRecorder(stream); recorder.ondataavailable = event => event.data.size && chunks.push(event.data)
  recorder.onstop = () => { stream.getTracks().forEach(track => track.stop()); audio.value = new File([new Blob(chunks, { type: recorder.mimeType })], `meeting-${Date.now()}.webm`, { type: recorder.mimeType }); recording.value = false }
  recorder.start(); recording.value = true
}
async function save() { if (!form.title.trim()) return; saving.value = true; try { const row = await api.post('/meetings', { ...form, source: 'workbench' }); if (audio.value) await api.upload(`/meetings/${row.id}/audio`, audio.value); createOpen.value = false; await load(); selected.value = rows.value.find(item => item.id === row.id) || selected.value } finally { saving.value = false } }
function meetingMenu(event, row) { deleteMenu(event, recordRemoval('meeting', row.id, row.title, () => { if (selected.value?.id === row.id) selected.value = null; load() }, { title: '删除会议', menuLabel: '删除会议', description: `确认删除「${row.title}」？需要输入删除密码，删除后会议将从共享库移除。` })) }
onMounted(async () => { await load(); try { const r = await api.get('/meetings/options'); departments.value = r.departments || []; users.value = r.users || [] } catch {} })
onBeforeUnmount(() => { if (recording.value) recorder?.stop() })
</script>
<style scoped>
.meeting-grid { display: grid; grid-template-columns: minmax(320px, .8fr) minmax(0, 1.5fr); gap: 16px; align-items: stretch; }.meeting-list, .meeting-detail, .meeting-empty { min-height: 560px; }.list-toolbar { display: flex; gap: 8px; padding-bottom: 14px; border-bottom: 1px solid var(--jc-line); }.meeting-row { display: grid; gap: 7px; width: 100%; padding: 15px 4px; border: 0; border-bottom: 1px solid var(--jc-line-2); background: none; text-align: left; font: inherit; cursor: pointer; color: var(--jc-ink-2); }.meeting-row.active { background: var(--jc-brand-50); }.meeting-row-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }.meeting-snippet { color: var(--jc-ink-3); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }.detail-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }.detail-head h2 { margin: 6px 0 20px; }.eyebrow { color: var(--jc-ink-3); font-size: 12px; }.body-text, .transcript { white-space: pre-wrap; line-height: 1.8; min-height: 180px; }.action-list { padding-left: 20px; }.action-list li { display: grid; gap: 4px; margin: 10px 0; }.action-list span { color: var(--jc-ink-3); font-size: 12px; }.two { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }.record-controls { display:flex; align-items:center; gap:10px; margin-bottom:8px; }@media(max-width: 800px){.meeting-grid{grid-template-columns:1fr}.meeting-list{min-height:0}.meeting-detail,.meeting-empty{min-height:400px}}@media(max-width:500px){.two{grid-template-columns:1fr}}
</style>
