import captureURL from './voiceCapture.worklet.js?url&no-inline'

const RATE = 16000
const PHASES = 64

// 输入设备常用 44.1/48 kHz。窗函数低通滤波和重采样同时进行，防止高频混叠成语音。
// 每种小数位置只建一次系数表，60 秒录音不必对每个采样点重复计算三角函数。
function resample(samples, rate) {
  if (rate === RATE) return samples
  const ratio = rate / RATE
  const cutoff = Math.min(1, 1 / ratio) * 0.90
  const radius = Math.ceil(10 * Math.max(1, ratio))
  const kernels = Array.from({ length: PHASES + 1 }, (_, phase) => {
    const taps = new Float32Array(radius * 2)
    let sum = 0
    for (let i = 0; i < taps.length; i++) {
      const t = i + 1 - radius - phase / PHASES
      const x = Math.PI * cutoff * t
      taps[i] = (x ? Math.sin(x) / x : 1) * (0.5 + 0.5 * Math.cos(Math.PI * t / radius))
      sum += taps[i]
    }
    return taps.map(v => v / sum)
  })
  const output = new Float32Array(Math.floor(samples.length / ratio))
  for (let i = 0; i < output.length; i++) {
    const pos = i * ratio
    const base = Math.floor(pos)
    const start = base + 1 - radius
    const taps = kernels[Math.round((pos - base) * PHASES)]
    let value = 0
    const end = Math.min(taps.length, samples.length - start)
    for (let k = Math.max(0, -start); k < end; k++) value += samples[start + k] * taps[k]
    output[i] = value
  }
  return output
}

export function waveFile(samples, rate) {
  const pcm = resample(samples, rate)
  const bytes = new ArrayBuffer(44 + pcm.length * 2)
  const view = new DataView(bytes)
  function label(pos, word) {
    for (let i = 0; i < word.length; i++) view.setUint8(pos + i, word.charCodeAt(i))
  }
  label(0, 'RIFF')
  view.setUint32(4, bytes.byteLength - 8, true)
  label(8, 'WAVEfmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, RATE, true)
  view.setUint32(28, RATE * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  label(36, 'data')
  view.setUint32(40, bytes.byteLength - 44, true)
  let audible = 0
  for (let i = 0; i < pcm.length; i++) {
    const value = Math.max(-1, Math.min(1, pcm[i]))
    if (Math.abs(value) > 0.002) audible++
    view.setInt16(44 + 2 * i, Math.round(value * (value < 0 ? 32768 : 32767)), true)
  }
  if (pcm.length < RATE / 4 || audible < RATE * 0.02) return null
  return new File([bytes], 'voice.wav', { type: 'audio/wav' })
}

export async function captureNode(context, onData) {
  if (context.audioWorklet && window.AudioWorkletNode) {
    try {
      await context.audioWorklet.addModule(captureURL)
      const node = new AudioWorkletNode(context, 'jc-voice-capture', {
        channelCount: 1, channelCountMode: 'explicit', outputChannelCount: [1],
      })
      node.port.onmessage = ({ data }) => onData(data)
      return node
    } catch { /* 部分内置浏览器不支持 worklet 模块，使用兼容的录音节点。 */ }
  }
  const node = context.createScriptProcessor(2048, 1, 1)
  node.onaudioprocess = e => onData(e.inputBuffer.getChannelData(0))
  return node
}
