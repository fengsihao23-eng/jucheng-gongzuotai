// 仅复制单声道输入，输出保持静音，避免监听回声。
class VoiceCapture extends AudioWorkletProcessor {
  process(inputs) {
    const mono = inputs[0]?.[0]
    if (mono?.length) this.port.postMessage(mono)
    return true
  }
}
registerProcessor('jc-voice-capture', VoiceCapture)
