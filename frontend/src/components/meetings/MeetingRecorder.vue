<template>
  <el-dialog
    :model-value="modelValue"
    :title="targetMeeting ? `补充录音 / 上传音频 · ${targetMeeting.title}` : '工作台云端会议录音舱'"
    width="min(760px, 95vw)"
    :close-on-click-modal="!recording"
    :close-on-press-escape="!recording"
    @update:model-value="handleClose"
  >
    <div class="rec-shell">
      <!-- 顶部基础信息配置（仅新建会议时展示） -->
      <div v-if="!targetMeeting" class="rec-meta-grid">
        <div class="field-span">
          <label class="field-label">会议标题</label>
          <el-input v-model="form.title" maxlength="200" placeholder="例如：智慧校园二期产品方案评审会" :disabled="recording" />
        </div>
        <div>
          <label class="field-label">共享可见范围</label>
          <el-select v-model="form.visibility" style="width: 100%" :disabled="recording">
            <el-option label="全公司共享" value="company" />
            <el-option label="指定部门可见" value="department" />
            <el-option label="指定成员可见" value="selected" />
          </el-select>
        </div>
        <div>
          <label class="field-label">转写完成后处理</label>
          <div class="auto-opt">
            <el-switch v-model="autoAnalyze" />
            <span class="jc-small jc-muted">自动 AI 整理并生成方案白板</span>
          </div>
        </div>
        <div v-if="form.visibility === 'department'" class="field-span">
          <label class="field-label">共享部门</label>
          <el-select v-model="form.department_ids" multiple filterable style="width: 100%" :disabled="recording">
            <el-option v-for="item in departments" :key="item.id" :value="item.id" :label="item.name" />
          </el-select>
        </div>
        <div v-if="form.visibility === 'selected'" class="field-span">
          <label class="field-label">共享成员</label>
          <el-select v-model="form.member_ids" multiple filterable style="width: 100%" :disabled="recording">
            <el-option v-for="item in users" :key="item.id" :value="item.id" :label="item.name + (item.department ? ` · ${item.department}` : '')" />
          </el-select>
        </div>
      </div>

      <!-- 模式切换：现场直录 vs 上传外部音视频 -->
      <el-segmented v-model="mode" :options="[{ label: '工作台现场录音', value: 'record' }, { label: '上传录音 / 外部文件', value: 'upload' }]" :disabled="recording" />

      <!-- 现场录音舱 -->
      <div v-if="mode === 'record'" class="studio-card" :class="{ live: recording, paused }">
        <div class="studio-top">
          <div class="live-status">
            <span class="live-dot" :class="{ on: recording && !paused, warn: paused }"></span>
            <strong>{{ recording ? (paused ? '录音已暂停' : '正在云端录音') : (finishedBlob ? '录音已完成，等待上传合并' : '准备就绪，一键开启云端录音') }}</strong>
          </div>
          <div class="cloud-badge" v-if="recording || uploadedChunks > 0">
            <span class="jc-dot up"></span>
            云端已自动暂存 {{ uploadedChunks }} 片
          </div>
        </div>

        <div class="timer-row">
          <div class="timer jc-num">{{ fmtClock(elapsedSeconds) }}</div>
          <canvas ref="waveCanvas" class="wave-canvas" width="420" height="58"></canvas>
        </div>

        <div class="studio-controls">
          <el-button v-if="!recording" type="primary" size="large" :loading="starting" @click="startRecording">
            {{ finishedBlob ? '重新开始录音' : '开始现场录音' }}
          </el-button>
          <template v-else>
            <el-button size="large" @click="togglePause">{{ paused ? '继续录音' : '暂停' }}</el-button>
            <el-button type="danger" size="large" :loading="finalizing" @click="stopAndSave">停止并保存云端自动转写</el-button>
          </template>
        </div>

        <p v-if="micError" class="jc-down jc-small studio-hint">{{ micError }}</p>
        <p v-else class="jc-muted jc-small studio-hint">
          录音开始即在云端建立会议草稿，每 15 秒自动切片保存至云端防止长录音丢失；结束后后台流式转写并可自动触发 AI 整理与方案白板生成。
        </p>

        <!-- 实时现场重点打点 -->
        <div v-if="recording || bookmarks.length" class="bookmark-box">
          <div class="bookmark-add" v-if="recording">
            <el-input
              v-model="bookmarkInput"
              size="small"
              placeholder="随时记下当前重点/决策/待办，按回车打上时间戳…"
              @keyup.enter="addBookmark"
            />
            <el-button size="small" type="primary" plain @click="addBookmark">打点 {{ fmtClock(elapsedSeconds) }}</el-button>
          </div>
          <div v-if="bookmarks.length" class="bookmark-list">
            <span v-for="(bm, idx) in bookmarks" :key="idx" class="bm-chip">
              <b class="jc-num">{{ bm.time_label }}</b>
              <span>{{ bm.note }}</span>
              <button type="button" class="bm-del" @click="bookmarks.splice(idx, 1)">×</button>
            </span>
          </div>
        </div>
      </div>

      <!-- 上传外部录音或纯文本新建 -->
      <div v-else class="upload-card">
        <div class="drop-zone" @dragover.prevent @drop.prevent="onDrop">
          <input ref="fileInput" type="file" accept="audio/*,video/*" class="hidden-file" @change="onFilePick" />
          <div v-if="!pickedFile" class="drop-empty" @click="fileInput?.click()">
            <div class="drop-title">点击选择或拖入会议录音 / 视频文件</div>
            <div class="jc-small jc-muted">支持 WebM / MP3 / WAV / M4A / MP4 / OGG，最大 400 MB（支持 4 小时以上长会议流式转写）</div>
          </div>
          <div v-else class="drop-picked">
            <div>
              <strong>{{ pickedFile.name }}</strong>
              <div class="jc-small jc-muted">{{ (pickedFile.size / 1024 / 1024).toFixed(2) }} MB</div>
            </div>
            <el-button size="small" text type="danger" @click="pickedFile = null">清除</el-button>
          </div>
        </div>

        <div v-if="!targetMeeting" class="manual-block">
          <label class="field-label">或直接粘贴已有转写 / 会议纪要（选填）</label>
          <el-input v-model="form.transcript" type="textarea" :rows="4" placeholder="如果已有文字稿，可直接粘贴，保存后立即 AI 整理并生成方案白板" />
        </div>
      </div>
    </div>

    <template #footer>
      <div class="dlg-foot">
        <span class="jc-small jc-muted" v-if="activeMeetingId && recording">云端草稿 ID #{{ activeMeetingId }} 保护中</span>
        <div class="foot-btns">
          <el-button :disabled="recording || finalizing" @click="handleClose(false)">取消</el-button>
          <el-button
            v-if="mode === 'upload'"
            type="primary"
            :loading="finalizing"
            @click="submitUploadOrManual"
          >
            {{ pickedFile ? '上传云端并自动转写' : '保存会议并进入工作台' }}
          </el-button>
          <el-button
            v-else-if="finishedBlob && !recording"
            type="primary"
            :loading="finalizing"
            @click="finalizeFinishedRecording"
          >
            保存并触发自动转写
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { ElMessage } from 'element-plus'
import { onBeforeUnmount, reactive, ref, watch } from 'vue'
import api from '@/api/client'

const props = defineProps({
  modelValue: Boolean,
  departments: { type: Array, default: () => [] },
  users: { type: Array, default: () => [] },
  targetMeeting: { type: Object, default: null },
  initialMode: { type: String, default: 'record' },
})
const emit = defineEmits(['update:modelValue', 'saved'])

const mode = ref('record')
const autoAnalyze = ref(true)
const form = reactive({
  title: '',
  visibility: 'company',
  department_ids: [],
  member_ids: [],
  transcript: '',
})

const recording = ref(false)
const paused = ref(false)
const starting = ref(false)
const finalizing = ref(false)
const elapsedSeconds = ref(0)
const uploadedChunks = ref(0)
const activeMeetingId = ref(null)
const micError = ref('')
const bookmarkInput = ref('')
const bookmarks = ref([])
const pickedFile = ref(null)
const fileInput = ref(null)
const waveCanvas = ref(null)
const finishedBlob = ref(null)

let mediaStream = null
let mediaRecorder = null
let audioCtx = null
let analyser = null
let rafId = 0
let timerId = 0
let sessionId = ''
let chunkSeq = 0
let allParts = []
let chunkQueue = Promise.resolve()
let activeMime = 'audio/webm'

function defaultTitle() {
  const d = new Date()
  const pad = n => String(n).padStart(2, '0')
  return `工作台会议 ${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function fmtClock(sec) {
  const s = Math.max(0, Math.floor(sec || 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  const pad = n => String(n).padStart(2, '0')
  return h ? `${pad(h)}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`
}

function pickMimeType() {
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus']
  if (typeof MediaRecorder === 'undefined') return ''
  return candidates.find(t => MediaRecorder.isTypeSupported?.(t)) || ''
}

function resetState() {
  mode.value = props.initialMode || 'record'
  form.title = defaultTitle()
  form.visibility = 'company'
  form.department_ids = []
  form.member_ids = []
  form.transcript = ''
  elapsedSeconds.value = 0
  uploadedChunks.value = 0
  activeMeetingId.value = props.targetMeeting?.id || null
  micError.value = ''
  bookmarkInput.value = ''
  bookmarks.value = []
  pickedFile.value = null
  finishedBlob.value = null
  allParts = []
  chunkSeq = 0
}

watch(() => props.modelValue, (open) => {
  if (open) resetState()
})

function drawWave() {
  const canvas = waveCanvas.value
  if (!canvas || !analyser) return
  const ctx = canvas.getContext('2d')
  const buf = new Uint8Array(analyser.frequencyBinCount)
  const bars = 36
  const loop = () => {
    if (!recording.value) return
    rafId = requestAnimationFrame(loop)
    ctx.clearRect(0, 0, canvas.width, canvas.height)
    analyser.getByteFrequencyData(buf)
    const step = Math.max(1, Math.floor(buf.length / bars))
    const barW = (canvas.width - (bars - 1) * 4) / bars
    for (let i = 0; i < bars; i++) {
      const val = paused.value ? 6 : Math.max(6, (buf[i * step] / 255) * (canvas.height - 6))
      const x = i * (barW + 4)
      const y = (canvas.height - val) / 2
      ctx.fillStyle = paused.value ? '#a9abb1' : '#1b3275'
      ctx.beginPath()
      ctx.roundRect?.(x, y, barW, val, 3)
      ctx.fill()
    }
  }
  loop()
}

function cleanupAudioHardware() {
  if (rafId) { cancelAnimationFrame(rafId); rafId = 0 }
  if (timerId) { clearInterval(timerId); timerId = 0 }
  if (mediaStream) {
    mediaStream.getTracks().forEach(t => t.stop())
    mediaStream = null
  }
  if (audioCtx) {
    audioCtx.close().catch(() => {})
    audioCtx = null
    analyser = null
  }
  window.removeEventListener('beforeunload', onBeforeUnload)
}

function onBeforeUnload(e) {
  if (recording.value) {
    e.preventDefault()
    e.returnValue = '当前正在录音，离开页面将中断录制。'
  }
}

async function ensureMeetingDraft() {
  if (props.targetMeeting?.id) return props.targetMeeting.id
  if (activeMeetingId.value) return activeMeetingId.value
  const title = form.title.trim() || defaultTitle()
  const row = await api.post('/meetings', {
    title,
    visibility: form.visibility,
    department_ids: form.department_ids,
    member_ids: form.member_ids,
    source: 'workbench',
  })
  activeMeetingId.value = row.id
  return row.id
}

async function startRecording() {
  micError.value = ''
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
    micError.value = '当前浏览器不支持网页麦克风录音（需要 HTTPS 或 localhost 安全上下文），请改用“上传录音”。'
    return
  }
  if (!props.targetMeeting) {
    if (form.visibility === 'department' && !form.department_ids.length) {
      ElMessage.warning('请先选择共享部门')
      return
    }
    if (form.visibility === 'selected' && !form.member_ids.length) {
      ElMessage.warning('请先选择共享成员')
      return
    }
  }
  starting.value = true
  try {
    const mid = await ensureMeetingDraft()
    mediaStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    activeMime = pickMimeType()
    mediaRecorder = activeMime ? new MediaRecorder(mediaStream, { mimeType: activeMime }) : new MediaRecorder(mediaStream)
    activeMime = mediaRecorder.mimeType || activeMime || 'audio/webm'

    sessionId = `rec_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`
    chunkSeq = 0
    uploadedChunks.value = 0
    elapsedSeconds.value = 0
    allParts = []
    finishedBlob.value = null
    chunkQueue = Promise.resolve()

    mediaRecorder.ondataavailable = (ev) => {
      if (!ev.data || !ev.data.size) return
      allParts.push(ev.data)
      const seq = chunkSeq++
      const blobPart = ev.data
      const secNow = elapsedSeconds.value
      chunkQueue = chunkQueue.then(async () => {
        try {
          const ext = activeMime.includes('mp4') ? 'm4a' : 'webm'
          const file = new File([blobPart], `chunk-${seq}.${ext}`, { type: activeMime })
          await api.upload(`/meetings/${mid}/audio/chunk`, file, {
            session_id: sessionId,
            seq: String(seq),
            duration_seconds: String(secNow),
          }, { silent: true })
          uploadedChunks.value += 1
        } catch {
          // 单个分片网络波动不中断录音，结束时会整体兜底上传完整封装文件
        }
      })
    }

    const AudioContextCtor = window.AudioContext || window.webkitAudioContext
    if (AudioContextCtor) {
      audioCtx = new AudioContextCtor()
      const src = audioCtx.createMediaStreamSource(mediaStream)
      analyser = audioCtx.createAnalyser()
      analyser.fftSize = 128
      src.connect(analyser)
    }

    recording.value = true
    paused.value = false
    mediaRecorder.start(15000) // 每 15 秒自动云端切片暂存
    timerId = window.setInterval(() => {
      if (!paused.value) elapsedSeconds.value += 1
    }, 1000)
    window.addEventListener('beforeunload', onBeforeUnload)
    requestAnimationFrame(drawWave)
  } catch (err) {
    cleanupAudioHardware()
    recording.value = false
    micError.value = err?.name === 'NotAllowedError'
      ? '麦克风权限被拒绝，请在浏览器地址栏允许麦克风访问后重试。'
      : (err?.message || '无法启动麦克风录音')
  } finally {
    starting.value = false
  }
}

function togglePause() {
  if (!mediaRecorder || !recording.value) return
  if (paused.value) {
    mediaRecorder.resume?.()
    paused.value = false
  } else {
    mediaRecorder.pause?.()
    paused.value = true
  }
}

function addBookmark() {
  const note = bookmarkInput.value.trim()
  if (!note) return
  bookmarks.value.push({
    time_seconds: elapsedSeconds.value,
    time_label: fmtClock(elapsedSeconds.value),
    note,
  })
  bookmarkInput.value = ''
}

function stopAndSave() {
  if (!mediaRecorder || !recording.value || finalizing.value) return
  finalizing.value = true
  const rec = mediaRecorder
  rec.onstop = async () => {
    recording.value = false
    paused.value = false
    cleanupAudioHardware()
    await chunkQueue
    finishedBlob.value = new Blob(allParts, { type: activeMime || 'audio/webm' })
    await finalizeFinishedRecording()
  }
  rec.stop()
}

async function finalizeFinishedRecording() {
  if (!activeMeetingId.value) return
  finalizing.value = true
  try {
    const ext = activeMime.includes('mp4') ? 'm4a' : (activeMime.includes('ogg') ? 'ogg' : 'webm')
    const filename = `meeting-${activeMeetingId.value}-${Date.now()}.${ext}`
    const fd = new FormData()
    fd.append('session_id', sessionId)
    fd.append('filename', filename)
    fd.append('duration_seconds', String(elapsedSeconds.value))
    fd.append('auto_analyze', String(autoAnalyze.value))
    fd.append('bookmarks', JSON.stringify(bookmarks.value))
    if (finishedBlob.value && finishedBlob.value.size > 0) {
      fd.append('file', new File([finishedBlob.value], filename, { type: activeMime || 'audio/webm' }))
    }
    const updated = await api.post(`/meetings/${activeMeetingId.value}/audio/finalize`, fd, { timeout: 240000 })
    ElMessage.success('录音已保存至云端，后台已启动自动转写')
    emit('saved', updated)
    emit('update:modelValue', false)
  } finally {
    finalizing.value = false
  }
}

function onFilePick(e) {
  pickedFile.value = e.target.files?.[0] || null
}

function onDrop(e) {
  const f = e.dataTransfer?.files?.[0]
  if (f) pickedFile.value = f
}

async function submitUploadOrManual() {
  if (!props.targetMeeting && !form.title.trim()) {
    ElMessage.warning('请填写会议标题')
    return
  }
  if (props.targetMeeting && !pickedFile.value) {
    ElMessage.warning('请选择要上传的录音文件')
    return
  }
  finalizing.value = true
  try {
    let row = props.targetMeeting
    if (!row) {
      row = await api.post('/meetings', {
        title: form.title.trim(),
        visibility: form.visibility,
        department_ids: form.department_ids,
        member_ids: form.member_ids,
        transcript: form.transcript.trim(),
        source: 'workbench',
      })
    }
    if (pickedFile.value) {
      row = await api.upload(`/meetings/${row.id}/audio`, pickedFile.value, {
        duration_seconds: '0',
        auto_analyze: String(autoAnalyze.value),
      }, { timeout: 240000 })
      ElMessage.success('录音已上传至云端，正在后台自动转写')
    } else {
      ElMessage.success('会议已创建')
    }
    emit('saved', row)
    emit('update:modelValue', false)
  } finally {
    finalizing.value = false
  }
}

function handleClose(val) {
  if (recording.value) {
    ElMessage.warning('正在录音中，请先点击“停止并保存云端自动转写”')
    return
  }
  emit('update:modelValue', val)
}

onBeforeUnmount(cleanupAudioHardware)
</script>

<style scoped>
.rec-shell { display: grid; gap: 16px; }
.rec-meta-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.field-span { grid-column: 1 / -1; }
.field-label { display: block; font-size: 12.5px; color: var(--jc-ink-3); margin-bottom: 6px; font-weight: 500; }
.auto-opt { display: flex; align-items: center; gap: 10px; height: 32px; }

.studio-card {
  background: var(--jc-surface-2);
  border: 1px solid var(--jc-line);
  border-radius: 12px;
  padding: 20px;
  display: grid;
  gap: 16px;
  transition: border-color 0.2s ease, background 0.2s ease;
}
.studio-card.live { border-color: rgba(166, 61, 50, 0.42); background: #fdfaf8; }
.studio-card.paused { border-color: rgba(168, 116, 26, 0.42); }
.studio-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.live-status { display: flex; align-items: center; gap: 8px; font-size: 14px; }
.live-dot { width: 10px; height: 10px; border-radius: 50%; background: var(--jc-ink-4); }
.live-dot.on { background: var(--jc-down); box-shadow: 0 0 0 4px rgba(166, 61, 50, 0.16); animation: pulse 1.4s ease-in-out infinite; }
.live-dot.warn { background: var(--jc-warn); }
@keyframes pulse { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.18); } }
.cloud-badge { font-size: 12px; color: var(--jc-up); background: var(--jc-up-bg); padding: 4px 10px; border-radius: 999px; font-weight: 500; }

.timer-row { display: flex; align-items: center; justify-content: space-between; gap: 20px; flex-wrap: wrap; }
.timer { font-size: 38px; font-weight: 700; color: var(--jc-ink); letter-spacing: 0.03em; min-width: 130px; }
.wave-canvas { flex: 1; min-width: 220px; max-width: 100%; height: 58px; background: #fff; border: 1px solid var(--jc-line-2); border-radius: 8px; padding: 4px 8px; }

.studio-controls { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.studio-hint { margin: 0; line-height: 1.6; }

.bookmark-box { border-top: 1px solid var(--jc-line-2); padding-top: 12px; display: grid; gap: 10px; }
.bookmark-add { display: flex; gap: 8px; }
.bookmark-list { display: flex; flex-wrap: wrap; gap: 8px; }
.bm-chip {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px;
  background: var(--jc-brand-50); color: var(--jc-brand); font-size: 12px;
}
.bm-del { border: 0; background: none; color: inherit; cursor: pointer; font-size: 14px; line-height: 1; padding: 0 2px; }

.upload-card { display: grid; gap: 14px; }
.drop-zone {
  border: 1.5px dashed var(--jc-line);
  border-radius: 12px;
  background: var(--jc-surface-2);
  padding: 26px 20px;
  transition: border-color 0.15s ease;
}
.drop-zone:hover { border-color: var(--jc-brand); }
.hidden-file { display: none; }
.drop-empty { text-align: center; cursor: pointer; display: grid; gap: 6px; }
.drop-title { font-weight: 600; color: var(--jc-ink); font-size: 14px; }
.drop-picked { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.manual-block { display: grid; }

.dlg-foot { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; }
.foot-btns { display: flex; gap: 8px; margin-left: auto; }
@media (max-width: 600px) {
  .rec-meta-grid { grid-template-columns: 1fr; }
  .timer { font-size: 30px; }
}
</style>
