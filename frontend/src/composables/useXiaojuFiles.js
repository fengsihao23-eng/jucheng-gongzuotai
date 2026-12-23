import { computed, ref, shallowRef } from 'vue'
import { ElMessage } from 'element-plus'
import api, { openFile } from '@/api/client'

export const uploadFile = (f) => ({ ...f, source: 'upload', key: 'upload:' + f.id })
export const fileType = (name) => name?.match(/\.([a-z0-9]{1,10})$/i)?.[1].toUpperCase() || '文件'
export const fileSize = (bytes) => bytes < 1024 ? bytes + ' B' : bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(1) + ' MB'

export function taskFiles(task) {
  if (task?.shared_read_only) return []
  const files = new Map()
  for (const item of task?.workspace_files || []) {
    // 上传件由原始消息展示。老对话仅有沙箱副本时也应能恢复。
    const upload = item.path.match(/^uploads\/([0-9a-f]{32})_(.+)$/)
    const key = upload ? 'upload:' + upload[1] : 'workspace:' + item.path
    files.set(key, { ...item, key, filename: upload?.[2] || item.path.split('/').pop(),
      source: 'workspace', id: task.session_id })
  }
  for (const r of task?.business_results || []) {
    for (const item of r.files || []) {
      if (!item.url) continue
      const key = 'business:' + (item.id || item.url)
      files.set(key, { ...item, key, source: 'business', id: r.result_id, file_id: item.id,
        filename: item.filename || item.name || '导出文件' })
    }
  }
  return [...files.values()]
}

export function useXiaojuFiles({ messages, execution, taskCache, attachments, input, executing, canUsePersonal }) {
  const panelOpen = ref(false)
  const forkFiles = shallowRef([])
  const reference = shallowRef(null)
  function removeAttachment(id) {
    if (selectedFile.value?.id === id) closePreview()
    if (reference.value?.file.id === id) reference.value = null
    attachments.value = attachments.value.filter(f => f.id !== id)
  }
  const selectedFile = shallowRef(null)
  const expanded = ref(false)
  function visibleTask(task) {
    if (!task || canUsePersonal()) return task
    const privateRow = row => row?.data_source === 'wecom_cli' || row?.operation_id?.startsWith('wecom_cli.')
    const keys = ['business_actions', 'business_results', 'business_errors']
    if (!keys.some(key => task[key]?.some(privateRow))) return task
    const filtered = { ...task, message: '请先核验本人的企业微信连接，再重新查询。', artifacts: [], workspace_files: [] }
    for (const key of keys) filtered[key] = task[key]?.filter(row => !privateRow)
    return filtered
  }
  const taskFor = m => m.task_id && visibleTask(execution.value?.id === m.task_id ? execution.value : taskCache[m.task_id])
  const collection = computed(() => {
    const files = new Map(), outputs = new Map(), charts = new Map()
    function addTask(task) {
      if (!task || task.shared_read_only) return
      for (const art of task.artifacts || []) charts.set(art.id, art)
      for (const file of taskFiles(task)) {
        if (file.key.startsWith('upload:') && files.has(file.key)) continue
        const old = files.get(file.key)
        if (!old || file.source === 'workspace' && (old.size !== file.size || old.modified !== file.modified)) {
          outputs.set(file.key, task.id)
        }
        files.set(file.key, file)
      }
    }
    for (const m of messages.value) {
      for (const f of m.attachments || []) {
        const file = uploadFile(f)
        files.set(file.key, file)
        outputs.delete(file.key)
      }
      if (m.role === 'assistant') addTask(taskFor(m))
    }
    addTask(visibleTask(execution.value))
    for (const file of forkFiles.value) {
      if (!files.has(file.key)) files.set(file.key, file)
    }
    for (const f of attachments.value) {
      const file = uploadFile(f)
      files.set(file.key, file)
    }
    return { files, outputs, charts }
  })
  const sessionFiles = computed(() => [...collection.value.files.values()].reverse())
  const sessionArtifacts = computed(() => [...collection.value.charts.values()].reverse())
  const outputFiles = (t) => taskFiles(t).filter(f => collection.value.outputs.get(f.key) === t.id)
  function openPreview(f = null) {
    selectedFile.value = f
    panelOpen.value = true
  }
  function closePreview() {
    panelOpen.value = false
    selectedFile.value = null
    expanded.value = false
  }
  async function downloadFile(file) {
    try {
      if (file.source === 'workspace') return await api.download('/assistant/sessions/' + file.id + '/files', { path: file.path }, file.filename)
      if (file.source === 'upload') return await api.download('/assistant/business/files/' + file.id, null, file.filename)
      if (file.source === 'reply') return await downloadReport(file.task, 'docx')
      if (file.source === 'business') {
        if (file.id && file.file_id) {
          const result = await api.get('/assistant/business/results/' + file.id)
          const fresh = result.files?.find(f => f.id === file.file_id)
          if (!fresh?.url) return ElMessage.warning('原件已不可用，请重新查询。')
          const url = new URL(fresh.url, window.location.origin)
          if (url.pathname !== '/api/v1/files/' + file.file_id + '/download') return ElMessage.warning('原件链接无效，请重新查询。')
          return await openFile(url.pathname + url.search)
        }
        return await openFile(file.url)
      }
    } catch { /* 统一接口已提示 */ }
  }
  async function downloadReport(task, format) {
    try { await api.download('/assistant/tasks/' + task.id + '/report', { format }) } catch { /* 已提示 */ }
  }
  function previewReply(m) {
    openPreview({ source: 'reply', key: 'reply:' + m.task_id, task: taskFor(m), filename: '回复预览', text: taskFor(m)?.message || m.text })
  }
  function referenceFile(file, location, prompt, position) {
    if (file.source === 'upload' && !attachments.value.some(f => f.id === file.id)) {
      if (executing.value || attachments.value.length >= 20) return ElMessage.warning('请在任务完成后添加附件，每次最多 20 个')
      attachments.value.push({ id: file.id, filename: file.filename, size: file.size, content_type: file.content_type })
    }
    if (file.source !== 'reply') {
      reference.value = { file, location, request: { source: file.source, id: file.id, path: file.path || '', file_id: file.file_id, ...position } }
    } else reference.value = null
    const name = file.source === 'reply' ? '这份回复' : '《' + file.filename + '》'
    input.value = [input.value.trim(), '针对' + name + location + '，' + prompt].filter(Boolean).join('\n')
    expanded.value = false
  }
  return { visibleTask, forkFiles, reference, removeAttachment, panelOpen, selectedFile, expanded, sessionFiles, sessionArtifacts, taskFor, outputFiles,
    openPreview, closePreview, downloadFile, downloadReport, previewReply, referenceFile }
}
