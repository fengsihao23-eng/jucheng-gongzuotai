<template>
  <el-dialog :model-value="true" :title="entry.id ? '编辑知识' : '新建知识'" :before-close="close"
    :close-on-click-modal="false" width="min(900px, 96vw)" top="4vh" append-to-body class="kb-editor">
    <section v-if="preview" class="compare">
      <p v-if="preview.notice" role="status">{{ preview.notice }}</p>
      <p>{{ preview.assisted ? '小聚整理建议' : '自动整理建议' }} · {{ changes.length }} 处变化，勾选要采用的内容。还未保存到知识库。</p>
      <div v-for="item in changes" :key="item.label" class="change">
        <el-checkbox v-model="item.checked">{{ item.label }}</el-checkbox>
        <div class="sides">
          <div><b>当前内容</b><p>{{ item.before || '未填写' }}</p></div>
          <div><b>建议内容</b><p>{{ item.after || '未填写' }}</p></div>
        </div>
      </div>
    </section>
    <div v-else class="write">
      <div class="prompt">
        <el-input v-model="instruction" maxlength="1000" :disabled="busy" aria-label="小聚整理要求"
          placeholder="让小聚起草或改写，例如「起草一份新员工设备交接流程」" @keyup.enter="organize" />
        <el-button :icon="MagicStick" :loading="organizing" :disabled="saving" @click="organize">
          {{ entry.id || form.content_text ? '小聚整理' : '小聚起草' }}
        </el-button>
      </div>
      <KbDocForm v-model="form" writing :locked-department="!!entry.id" :disabled="busy" :tree="tree" :meta="meta" :roles="roles" />
      <label class="body-label" for="kb-article">正文 <small>{{ form.content_text.length }} 字</small></label>
      <el-input id="kb-article" v-model="form.content_text" type="textarea" :disabled="busy" :rows="10"
        placeholder="直接写正文，或在上方告诉小聚你希望如何起草、改写和分类。" />
      <p v-if="entry.source === 'upload'" class="hint">编辑的是知识库正文，原附件单独保留。</p>
      <p v-if="warn" role="alert" class="warning">{{ warn }}</p>
    </div>
    <template #footer>
      <template v-if="preview">
        <el-button @click="preview = null">返回编辑</el-button>
        <el-button type="primary" :disabled="!changes.some(item => item.checked)" @click="apply">采用并继续编辑</el-button>
      </template>
      <template v-else>
        <el-button :disabled="busy" @click="close">取消</el-button>
        <el-button type="primary" :loading="saving" :disabled="organizing" @click="save">确认保存</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { MagicStick } from '@element-plus/icons-vue'
import KbDocForm from '@/components/KbDocForm.vue'
import api from '@/api/client'
import { validScope } from './library'

const props = defineProps({ entry: Object, meta: Object, tree: Array, roles: Array })
const emit = defineEmits(['saved', 'close'])
const fields = [
  { label: '标题', keys: ['title'] }, { label: '分类', keys: ['category', 'subcategory'] },
  { label: '标签', keys: ['tags'] }, { label: '摘要', keys: ['summary'] }, { label: '正文', keys: ['content_text'] },
]
function pick(source) {
  return {
    title: source.title || '', content_text: source.content_text || '', summary: source.summary || '',
    tags: [...(source.tags || [])], category: source.category || '', subcategory: source.subcategory || '',
  }
}
const d = props.entry
const initial = { ...pick(d), visibility: d.visibility === 'private' ? 'private' : 'dept', visible_depts: d.department_code ? [d.department_code] : [] }
const form = ref({ ...initial, tags: [...initial.tags] })
const instruction = ref(''), warn = ref('')
const preview = ref(null), changes = ref([])
const saving = ref(false), organizing = ref(false)
const busy = computed(() => organizing.value || saving.value)
async function close() {
  if (busy.value) return
  if (instruction.value || JSON.stringify(form.value) !== JSON.stringify(initial)) {
    try {
      await ElMessageBox.confirm('尚未保存的修改会丢失，确定放弃吗？', '关闭编辑', { confirmButtonText: '放弃修改', cancelButtonText: '继续编辑' })
    } catch { return }
  }
  emit('close')
}
function display(source, keys) {
  return keys.map(key => Array.isArray(source[key]) ? source[key].join('、') : source[key]).filter(Boolean).join(' / ')
}
async function organize() {
  if (busy.value || preview.value) return
  const source = pick(form.value)
  if (![instruction.value, source.content_text, source.title].some(s => s.trim())) return ElMessage.warning('请先写下要求、标题或正文')
  organizing.value = true
  warn.value = ''
  try {
    const result = await api.post('/kb/organize', { ...source, department_code: form.value.visible_depts[0], doc_id: d.id || undefined, instruction: instruction.value.trim() }, { timeout: 120000, silent: true })
    const next = pick({ ...source, ...result })
    changes.value = fields.map(({ label, keys }) => ({
      label, keys, before: display(source, keys), after: display(next, keys), checked: true,
    })).filter(item => item.before !== item.after)
    if (!changes.value.length) return ElMessage.info(result.notice || '没有新的修改建议，当前内容已保留')
    preview.value = { ...next, assisted: result.assisted, notice: result.notice }
  } catch (e) { warn.value = e.message || '整理失败，可以继续手动编辑' }
  finally { organizing.value = false }
}
function apply() {
  for (const change of changes.value) {
    if (change.checked) for (const key of change.keys) form.value[key] = preview.value[key]
  }
  preview.value = null
}
async function save() {
  if (busy.value || preview.value) return
  if (!d.id && !validScope(props.meta, form.value)) return ElMessage.warning('请选择所属部门')
  const body = { ...pick(form.value), department_code: form.value.visible_depts[0] }
  if (!body.title.trim()) return ElMessage.warning('请填写标题')
  if (!body.category) return ElMessage.warning('请选择分类')
  if (!body.content_text.trim()) return ElMessage.warning('请填写正文')
  if (d.id && d.revision == null) return ElMessage.warning('缺少文档版本，请重新打开后再编辑')
  saving.value = true
  warn.value = ''
  try {
    const result = d.id
      ? await api.put('/kb/entries/' + d.id, { ...body, expected_revision: d.revision }, { silent: true })
      : await api.post('/kb/entries', body, { silent: true })
    emit('saved', result)
  } catch (e) { warn.value = (e.message || '保存失败') + '。当前草稿已保留。' }
  finally { saving.value = false }
}
</script>

<style scoped>
.prompt { display: flex; gap: 10px; padding: 12px; margin-bottom: 18px; border-radius: 10px; background: #f1f5fb; }
.body-label { display: flex; justify-content: space-between; color: var(--jc-ink); margin-bottom: 6px; }
.hint, small { font-size: 12px; color: #697489; }
.warning { color: var(--jc-down); }
.write, .compare { padding: 0 6px 3px; max-height: 69vh; overflow-y: auto; overscroll-behavior: contain; }
.write :deep(.el-textarea__inner) { line-height: 1.78; }
.compare > p { margin: 0 0 8px; }
.sides { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 10px; }
.sides > div { padding: 12px; background: #f4f5f8; border-radius: 8px; }
.sides > div + div { background: #eff8f4; }
.sides b { color: #5d697d; font-size: 12px; font-weight: 600; }
.sides p { margin: 6px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; color: #233149; line-height: 1.8; }
.change + .change { margin-top: 12px; }
@media (max-width: 620px) {
  .prompt { flex-wrap: wrap; justify-content: flex-end; }
  .sides { grid-template-columns: 1fr; }
  .write, .compare { max-height: 62dvh; }
}
</style>
