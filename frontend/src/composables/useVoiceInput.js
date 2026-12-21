// 浏览器原生 Web Speech API 实时中文语音输入（支持连续听写、实时中间字幕、计时与优雅降级）
import { onBeforeUnmount, ref } from 'vue'
import { ElMessage } from 'element-plus'

export function useVoiceInput({ onFinalText, lang = 'zh-CN' } = {}) {
  const SpeechRecognition = typeof window !== 'undefined'
    ? (window.SpeechRecognition || window.webkitSpeechRecognition)
    : null
  const supported = ref(Boolean(SpeechRecognition))
  const listening = ref(false)
  const interimText = ref('')
  const errorMessage = ref('')
  const durationSec = ref(0)

  let recognition = null
  let timer = null
  let manualStop = false

  function clearTimer() {
    if (timer) {
      clearInterval(timer)
      timer = null
    }
  }

  function cleanup() {
    clearTimer()
    listening.value = false
    interimText.value = ''
    durationSec.value = 0
  }

  function start() {
    if (recognition || listening.value) return
    errorMessage.value = ''

    if (!SpeechRecognition) {
      const msg = '当前浏览器暂不支持语音输入，建议使用新版 Chrome、Edge 或 Safari。'
      errorMessage.value = msg
      ElMessage.warning(msg)
      return
    }
    if (typeof window !== 'undefined' && !window.isSecureContext) {
      const msg = '语音输入需要在 HTTPS 或本机环境下使用，请通过正式 HTTPS 域名访问。'
      errorMessage.value = msg
      ElMessage.warning(msg)
      return
    }

    try {
      const rec = new SpeechRecognition()
      rec.lang = lang
      rec.continuous = true
      rec.interimResults = true
      rec.maxAlternatives = 1

      manualStop = false
      rec.onstart = () => {
        if (recognition !== rec || manualStop) return
        listening.value = true
        interimText.value = ''
        durationSec.value = 0
        clearTimer()
        timer = setInterval(() => { durationSec.value += 1 }, 1000)
      }

      rec.onresult = (event) => {
        if (recognition !== rec) return
        let interim = ''
        let finalChunk = ''
        for (let i = event.resultIndex; i < event.results.length; i += 1) {
          const item = event.results[i]
          const transcript = item?.[0]?.transcript || ''
          if (item.isFinal) finalChunk += transcript
          else interim += transcript
        }
        interimText.value = interim.trim()
        if (finalChunk.trim()) {
          onFinalText?.(finalChunk.trim())
        }
      }

      rec.onerror = (event) => {
        if (recognition !== rec) return
        const code = event?.error || ''
        if (code === 'aborted' && manualStop) return
        const map = {
          'not-allowed': '麦克风权限未开启，请在浏览器地址栏允许麦克风访问后重试。',
          'service-not-allowed': '当前环境禁止语音识别服务，请检查系统或浏览器隐私设置。',
          'audio-capture': '未检测到可用麦克风设备，请检查音频输入设备。',
          'no-speech': '暂时没有听到声音，请靠近麦克风后再说一次。',
          network: '语音识别网络连接中断，请检查网络后重试。',
        }
        const msg = map[code] || '语音识别已中断，可点击麦克风重新开始。'
        errorMessage.value = msg
        if (code !== 'no-speech') ElMessage.warning(msg)
        cleanup()
      }

      rec.onend = () => {
        if (recognition !== rec) return
        // 如果仍有未定稿的中间结果，结束时一并落入输入框，避免丢字
        if (interimText.value.trim()) {
          onFinalText?.(interimText.value.trim())
        }
        recognition = null
        cleanup()
      }

      recognition = rec
      rec.start()
    } catch {
      const msg = '无法启动麦克风，请确认浏览器权限设置。'
      errorMessage.value = msg
      ElMessage.warning(msg)
      recognition = null
      cleanup()
    }
  }

  function stop() {
    manualStop = true
    if (recognition) {
      try { recognition.stop() } catch { /* ignore */ }
    } else {
      cleanup()
    }
  }

  function toggle() {
    if (listening.value) stop()
    else start()
  }

  onBeforeUnmount(() => {
    manualStop = true
    if (recognition) {
      try { recognition.abort() } catch { /* ignore */ }
      recognition = null
    }
    cleanup()
  })

  return {
    supported,
    listening,
    interimText,
    errorMessage,
    durationSec,
    start,
    stop,
    toggle,
  }
}
