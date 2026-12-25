import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import api from '@/api/client'
import { captureNode, waveFile } from './voiceAudio'

const NO_SPEECH = '没有听清语音，请靠近麦克风再试。'
const DICTATE = '也可以点输入框，使用系统键盘的听写功能。'
const micDenied = () => /iPhone|iPad/.test(navigator.userAgent)
  ? '未获得麦克风权限。请在 iPhone 或 iPad 的设置中，允许当前应用使用麦克风。'
  : '未获得麦克风权限。请在系统隐私设置和当前网站设置中允许使用麦克风。'

export function useVoiceInput({ onFinalText, lang = 'zh-CN' } = {}) {
  const Context = window.AudioContext || window.webkitAudioContext
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
  const status = ref('idle')
  const listening = computed(() => status.value === 'recording')
  const busy = computed(() => status.value !== 'idle')
  const interimText = ref('')
  const errorMessage = ref('')
  const durationSec = ref(0)
  const limit = ref(60)
  const remainingSec = computed(() => Math.max(0, limit.value - durationSec.value))
  const audioLevel = ref(0)
  const waveBars = ref([0.2, 0.35, 0.25, 0.4, 0.3, 0.2])
  const silenceHint = ref('')
  const hasSpoken = ref(false)
  const available = ref(null)
  const canImport = computed(() => Boolean(Context && available.value))
  let current = null
  let preflight
  let lastSpeechAt = 0
  let startedAt = 0
  let lastWaveUpdate = 0

  function resetVoiceTelemetry() {
    audioLevel.value = 0
    waveBars.value = [0.2, 0.35, 0.25, 0.4, 0.3, 0.2]
    silenceHint.value = ''
    hasSpoken.value = false
    lastSpeechAt = 0
    startedAt = 0
  }

  function pushAudioFrame(data) {
    let sumSq = 0
    for (let i = 0; i < data.length; i++) sumSq += data[i] * data[i]
    const rms = Math.sqrt(sumSq / Math.max(1, data.length))
    const normalized = Math.min(1, rms * 11)
    const now = Date.now()
    if (rms > 0.012) {
      hasSpoken.value = true
      lastSpeechAt = now
      if (silenceHint.value) silenceHint.value = ''
    }
    if (now - lastWaveUpdate >= 90) {
      lastWaveUpdate = now
      audioLevel.value = normalized
      const base = Math.max(0.14, normalized)
      waveBars.value = [
        Math.min(1, base * (0.62 + Math.random() * 0.28)),
        Math.min(1, base * (0.85 + Math.random() * 0.25)),
        Math.min(1, base * (1.0 + Math.random() * 0.2)),
        Math.min(1, base * (0.9 + Math.random() * 0.22)),
        Math.min(1, base * (0.72 + Math.random() * 0.28)),
        Math.min(1, base * (0.55 + Math.random() * 0.25)),
      ]
    }
  }

  async function checkAvailability() {
    preflight?.abort()
    const controller = new AbortController()
    preflight = controller
    try {
      const service = await api.get('/assistant/voice/status', null, {
        signal: controller.signal, silent: true, timeout: 5000,
      })
      if (controller.signal.aborted) return
      available.value = service?.available === true
      limit.value = Math.min(60, Math.max(1, Number(service?.max_seconds) || 60))
    } catch {
      if (!controller.signal.aborted) available.value = null
    }
  }

  function releaseMic(session) {
    clearInterval(session.timer)
    clearTimeout(session.timeout)
    session.stream?.getTracks().forEach(track => {
      track.onended = null
      track.stop()
    })
    if (session.node) {
      if (session.node.port) session.node.port.close()
      else session.node.onaudioprocess = null
      session.node.disconnect()
    }
    session.source?.disconnect()
    session.context?.close().catch(() => {})
    session.context = session.node = session.stream = session.source = null
  }

  function cancel() {
    const session = current
    current = null
    if (session) {
      session.controller.abort()
      releaseMic(session)
      try { session.recognition?.abort() } catch { /* 已结束 */ }
    }
    durationSec.value = 0
    interimText.value = ''
    errorMessage.value = ''
    resetVoiceTelemetry()
    status.value = 'idle'
  }

  function fail(session, text) {
    if (current !== session) return
    cancel()
    errorMessage.value = text
    if (!available.value) checkAvailability()
  }

  function finish(session, text) {
    if (current !== session) return
    if (!text?.trim()) return fail(session, NO_SPEECH)
    cancel()
    onFinalText?.(text.trim())
    return true
  }

  function begin(session) {
    clearTimeout(session.timeout)
    status.value = 'recording'
    const started = Date.now()
    startedAt = started
    lastSpeechAt = 0
    silenceHint.value = ''
    session.timer = setInterval(() => {
      const now = Date.now()
      durationSec.value = Math.floor((now - started) / 1000)
      // 原生 SpeechRecognition 无实时 PCM，用柔和动态波兜底
      if (session.recognition) {
        const active = hasSpoken.value && now - lastSpeechAt < 2000
        const lvl = active ? 0.55 : 0.22
        waveBars.value = Array.from({ length: 6 }, (_, idx) =>
          Math.min(1, Math.max(0.15, lvl * (0.65 + ((idx + durationSec.value) % 3) * 0.25))))
      }
      if (!hasSpoken.value && now - startedAt >= 4200) {
        silenceHint.value = '暂未检测到人声，请靠近麦克风说话'
      } else if (hasSpoken.value && lastSpeechAt && now - lastSpeechAt >= 5000) {
        silenceHint.value = '检测到持续静音，说完可点击「完成」立即转写'
      }
    }, 400)
    session.timeout = setTimeout(stop, limit.value * 1000)
  }

  async function transcribe(session, samples, rate) {
    if (session !== current) return
    releaseMic(session)
    status.value = 'transcribing'
    try {
      const file = waveFile(samples, rate)
      session.samples = null
      if (!file) return fail(session, NO_SPEECH)
      const result = await api.upload('/assistant/voice/transcribe', file, {}, {
        signal: session.controller.signal, silent: true, timeout: 90000,
      })
      return finish(session, result?.text)
    } catch (error) {
      if (session !== current) return
      fail(session, error.message || '语音转文字暂时不可用，请稍后重试。')
      if (available.value) checkAvailability()
    }
  }

  async function record(session) {
    try {
      // 在点击事件中同步启动音频上下文和权限请求，避免 iOS 认为缺少用户操作。
      const context = session.context = new Context()
      const resumed = context.resume().catch(() => {})
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true }, video: false,
      })
      if (current !== session) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      session.stream = stream
      stream.getAudioTracks().forEach(track => {
        track.onended = () => fail(session, '麦克风已断开，请检查设备后重试。')
      })
      await resumed
      if (current !== session) return
      const { sampleRate } = context
      session.samples = new Float32Array(sampleRate * limit.value)
      session.size = 0
      const node = await captureNode(context, data => {
        if (current !== session || !listening.value) return
        pushAudioFrame(data)
        const count = Math.min(data.length, session.samples.length - session.size)
        session.samples.set(data.subarray(0, count), session.size)
        session.size += count
        if (session.size === session.samples.length) stop()
      })
      if (current !== session) {
        node.port?.close()
        node.disconnect()
        return
      }
      session.node = node
      session.source = context.createMediaStreamSource(stream)
      session.source.connect(node)
      node.connect(context.destination)
      if (context.state !== 'running') await context.resume()
      if (current === session) begin(session)
    } catch (e) {
      const message = {
        NotAllowedError: micDenied(), SecurityError: micDenied(),
        NotFoundError: '未找到麦克风，请检查输入设备。',
        NotReadableError: '麦克风被占用或不可用，请关闭其他录音应用后重试。',
      }[e.name]
      fail(session, message || '当前页面无法录音，请使用系统浏览器打开工作台。')
    }
  }

  function native(session) {
    if (!Recognition) return fail(session, '当前环境无法启动语音输入。' + DICTATE)
    try {
      const rec = session.recognition = new Recognition()
      rec.lang = lang
      rec.continuous = true
      rec.interimResults = true
      rec.onstart = () => { if (session === current) begin(session) }
      rec.onresult = e => {
        if (current === session) {
          const text = Array.from(e.results, item => item[0]?.transcript || '').join('')
          if (text !== interimText.value) {
            hasSpoken.value = true
            lastSpeechAt = Date.now()
            silenceHint.value = ''
          }
          interimText.value = text
        }
      }
      rec.onend = () => finish(session, interimText.value)
      rec.onerror = e => {
        if (session !== current) return
        if (interimText.value.trim()) return finish(session, interimText.value)
        const msg = { 'not-allowed': micDenied(), 'audio-capture': '未找到可用麦克风。', 'no-speech': NO_SPEECH }[e.error]
        fail(session, msg || '当前浏览器无法进行语音识别。' + DICTATE)
      }
      rec.start()
    } catch {
      fail(session, '当前浏览器无法启动语音输入。' + DICTATE)
    }
  }

  function start() {
    if (busy.value) return
    cancel()
    if (!window.isSecureContext) {
      errorMessage.value = '语音输入需要通过 HTTPS 打开工作台。'
      return
    }
    const session = { controller: new AbortController() }
    current = session
    status.value = 'starting'
    session.timeout = setTimeout(() => fail(session, '麦克风未就绪，请检查录音权限后重试。'), 30000)
    if (Context && navigator.mediaDevices?.getUserMedia && available.value !== false) record(session)
    else native(session)
  }

  function stop() {
    const session = current
    if (!session || !listening.value) return
    if (session.recognition) {
      clearTimeout(session.timeout)
      clearInterval(session.timer)
      status.value = 'transcribing'
      session.timeout = setTimeout(() => finish(session, interimText.value), 2000)
      try { session.recognition.stop() } catch { finish(session, interimText.value) }
    } else {
      transcribe(session, session.samples.subarray(0, session.size), session.context.sampleRate)
    }
  }

  async function importRecording(file) {
    if (!file || busy.value || !canImport.value) return
    cancel()
    const session = { controller: new AbortController() }
    current = session
    status.value = 'transcribing'
    if (file.size > 10 * 1024 * 1024) return fail(session, '录音文件请控制在 10 MB 以内。')
    try {
      const context = session.context = new Context()
      const decoded = await context.decodeAudioData(await file.arrayBuffer())
      if (session !== current) return
      if (decoded.duration > limit.value) return fail(session, `请选择 ${limit.value} 秒以内的录音。`)
      const mono = new Float32Array(decoded.length)
      for (let n = 0; n < decoded.numberOfChannels; n++) {
        const channel = decoded.getChannelData(n)
        for (let i = 0; i < mono.length; i++) mono[i] += channel[i] / decoded.numberOfChannels
      }
      return await transcribe(session, mono, decoded.sampleRate)
    } catch {
      fail(session, '当前浏览器无法读取该录音，请改用 WAV 或 M4A 文件。')
    }
  }

  function toggle() {
    if (listening.value) stop()
    else if (busy.value) cancel()
    else start()
  }

  const onVisibility = () => {
    if (document.hidden && ['starting', 'recording'].includes(status.value)) cancel()
  }
  onMounted(() => {
    checkAvailability()
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', cancel)
  })
  onBeforeUnmount(() => {
    preflight?.abort()
    document.removeEventListener('visibilitychange', onVisibility)
    window.removeEventListener('pagehide', cancel)
    cancel()
  })

  return {
    status, listening, busy, interimText, durationSec, limit, remainingSec,
    audioLevel, waveBars, silenceHint, hasSpoken, errorMessage, canImport,
    importRecording, cancel, stop, toggle,
  }
}
