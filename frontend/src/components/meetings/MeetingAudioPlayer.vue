<template>
  <div class="audio-bar" v-if="meetingId && audio">
    <div class="audio-main">
      <button type="button" class="play-btn" :disabled="loading || !blobUrl" @click="togglePlay" :title="playing ? '暂停' : '播放'">
        <span v-if="loading" class="spin"></span>
        <span v-else-if="playing">❚❚</span>
        <span v-else>▶</span>
      </button>
      <div class="audio-track">
        <div class="audio-meta">
          <span class="audio-name jc-ellipsis">{{ audio.filename || '云端会议录音' }}</span>
          <span class="jc-num jc-small jc-muted">{{ fmtTime(currentTime) }} / {{ fmtTime(effectiveDuration) }}</span>
        </div>
        <input
          class="audio-range"
          type="range"
          min="0"
          :max="Math.max(1, effectiveDuration)"
          step="0.5"
          :value="currentTime"
          :disabled="!blobUrl"
          @input="onSeek"
        />
      </div>
      <div class="audio-actions">
        <el-button size="small" text @click="skip(-15)" :disabled="!blobUrl">-15s</el-button>
        <el-button size="small" text @click="skip(15)" :disabled="!blobUrl">+15s</el-button>
        <el-button size="small" plain @click="cycleRate" :disabled="!blobUrl">{{ rate }}x</el-button>
        <el-button size="small" link type="primary" @click="downloadAudio">下载</el-button>
      </div>
    </div>
    <p v-if="errorMsg" class="jc-down jc-small audio-err">{{ errorMsg }}</p>
    <audio
      ref="audioEl"
      :src="blobUrl || undefined"
      preload="metadata"
      @timeupdate="onTimeUpdate"
      @loadedmetadata="onLoadedMeta"
      @ended="playing = false"
      @play="playing = true"
      @pause="playing = false"
    />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api from '@/api/client'

const props = defineProps({
  meetingId: { type: Number, required: true },
  audio: { type: Object, default: null },
  durationHint: { type: Number, default: 0 },
})
const emit = defineEmits(['timeupdate'])

const audioEl = ref(null)
const blobUrl = ref('')
const loading = ref(false)
const playing = ref(false)
const currentTime = ref(0)
const duration = ref(0)
const rate = ref(1)
const errorMsg = ref('')

const effectiveDuration = computed(() => Math.max(duration.value || 0, props.durationHint || 0))

function fmtTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const r = s % 60
  const pad = n => String(n).padStart(2, '0')
  return h ? `${pad(h)}:${pad(m)}:${pad(r)}` : `${pad(m)}:${pad(r)}`
}

function revoke() {
  if (blobUrl.value) {
    URL.revokeObjectURL(blobUrl.value)
    blobUrl.value = ''
  }
}

async function loadStream() {
  revoke()
  playing.value = false
  currentTime.value = 0
  duration.value = props.durationHint || 0
  errorMsg.value = ''
  if (!props.meetingId || !props.audio) return
  loading.value = true
  try {
    const resp = await api.get(`/meetings/${props.meetingId}/audio/stream`, {}, { responseType: 'blob', silent: true })
    blobUrl.value = URL.createObjectURL(resp.data)
  } catch (err) {
    errorMsg.value = err?.message || '录音加载失败'
  } finally {
    loading.value = false
  }
}

function togglePlay() {
  const el = audioEl.value
  if (!el || !blobUrl.value) return
  if (el.paused) el.play().catch(() => {})
  else el.pause()
}

function onLoadedMeta() {
  const el = audioEl.value
  if (el && Number.isFinite(el.duration) && el.duration > 0) duration.value = el.duration
}

function onTimeUpdate() {
  const el = audioEl.value
  if (!el) return
  currentTime.value = el.currentTime || 0
  emit('timeupdate', currentTime.value)
}

function onSeek(e) {
  const el = audioEl.value
  const t = Number(e.target.value || 0)
  currentTime.value = t
  if (el) el.currentTime = t
}

function skip(delta) {
  const el = audioEl.value
  if (!el) return
  const next = Math.max(0, Math.min(effectiveDuration.value || 99999, (el.currentTime || 0) + delta))
  el.currentTime = next
  currentTime.value = next
}

function cycleRate() {
  const list = [1, 1.25, 1.5, 2]
  rate.value = list[(list.indexOf(rate.value) + 1) % list.length]
  if (audioEl.value) audioEl.value.playbackRate = rate.value
}

function seekTo(seconds) {
  const el = audioEl.value
  const target = Math.max(0, Number(seconds || 0))
  currentTime.value = target
  if (el && blobUrl.value) {
    el.currentTime = target
    el.play().catch(() => {})
  }
}

function downloadAudio() {
  api.download(`/meetings/${props.meetingId}/audio/stream`, {}, props.audio?.filename || `meeting-${props.meetingId}.webm`)
}

watch(() => [props.meetingId, props.audio?.id], loadStream, { immediate: true })
onBeforeUnmount(revoke)

defineExpose({ seekTo })
</script>

<style scoped>
.audio-bar {
  background: var(--jc-surface-2);
  border: 1px solid var(--jc-line);
  border-radius: 10px;
  padding: 12px 14px;
}
.audio-main {
  display: flex;
  align-items: center;
  gap: 12px;
}
.play-btn {
  width: 38px;
  height: 38px;
  border-radius: 50%;
  border: 0;
  background: var(--jc-brand);
  color: #fff;
  font-size: 13px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  transition: background 0.15s ease, transform 0.15s ease;
}
.play-btn:hover:not(:disabled) { background: var(--jc-brand-600); transform: scale(1.03); }
.play-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.audio-track { flex: 1; min-width: 0; display: grid; gap: 5px; }
.audio-meta { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.audio-name { font-size: 13px; font-weight: 500; color: var(--jc-ink); }
.audio-range { width: 100%; accent-color: var(--jc-brand); cursor: pointer; margin: 0; }
.audio-actions { display: flex; align-items: center; gap: 4px; flex-shrink: 0; }
.audio-err { margin: 6px 0 0; }
.spin {
  width: 14px; height: 14px; border: 2px solid rgba(255,255,255,.35);
  border-top-color: #fff; border-radius: 50%; animation: sp .8s linear infinite;
}
@keyframes sp { to { transform: rotate(360deg); } }
@media (max-width: 680px) {
  .audio-main { flex-wrap: wrap; }
  .audio-actions { width: 100%; justify-content: flex-end; }
}
</style>
