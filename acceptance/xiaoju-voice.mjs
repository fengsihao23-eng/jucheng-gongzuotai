// 隔离浏览器验收。音频来自合成波形，所有 API 请求在本地拦截，不读取真实麦克风。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15264'
assert.equal(new URL(web).hostname, '127.0.0.1')
const out = process.env.OUT || '/tmp/xiaoju-voice'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome' })
const errors = []
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
let checks = 0
function check(ok, message) {
  assert.ok(ok, message)
  checks++
  console.log('PASS', message)
}

// 生成 48k 双声道输入，内含超出目标奈奎斯特频率的分量，核对导入时不会混叠。
function wav(seconds = 1, rate = 48000) {
  const size = rate * seconds, bytes = Buffer.alloc(44 + size * 4)
  bytes.write('RIFF'); bytes.writeUInt32LE(bytes.length - 8, 4); bytes.write('WAVEfmt ', 8)
  bytes.writeUInt32LE(16, 16); bytes.writeUInt16LE(1, 20); bytes.writeUInt16LE(2, 22)
  bytes.writeUInt32LE(rate, 24); bytes.writeUInt32LE(rate * 4, 28)
  bytes.writeUInt16LE(4, 32); bytes.writeUInt16LE(16, 34); bytes.write('data', 36)
  bytes.writeUInt32LE(size * 4, 40)
  for (let i = 0; i < size; i++) {
    const phase = i * 2 * Math.PI / rate
    bytes.writeInt16LE(Math.round(14000 * Math.sin(phase * 440)), 44 + i * 4)
    bytes.writeInt16LE(Math.round(14000 * Math.sin(phase * 12000)), 46 + i * 4)
  }
  return bytes
}

function frequency(data, hz) {
  let x = 0, y = 0
  const n = (data.length - 44) / 2
  for (let i = 0; i < n; i++) {
    const value = data.readInt16LE(44 + i * 2)
    const phase = i * 2 * Math.PI * hz / 16000
    x += value * Math.cos(phase); y += value * Math.sin(phase)
  }
  return 2 * Math.hypot(x, y) / n
}

async function fixture({ width = 1334, mode = 'normal', available = true, max = 60, drawer = false, oldWebkit = false } = {}) {
  const mobile = width <= 430
  const ctx = await browser.newContext({
    viewport: { width, height: mobile ? 812 : 900 }, locale: 'zh-CN', reducedMotion: 'reduce',
    isMobile: mobile, hasTouch: mobile,
    ...(mobile ? { userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 MicroMessenger/8.0.50' } : {}),
  })
  await ctx.addInitScript(({ mode, oldWebkit }) => {
    localStorage.setItem('jc_token', 'local-fixture')
    window.mockAudio = { mode, nativeCalls: 0, recordings: 0, tracks: [] }
    const test = window.mockAudio
    if (oldWebkit) Object.defineProperty(window, 'AudioWorkletNode', { value: undefined })
    Object.defineProperty(navigator.mediaDevices, 'getUserMedia', { value: async () => {
      test.recordings++
      if (test.mode === 'denied') throw new DOMException('Not allowed', 'NotAllowedError')
      if (test.mode === 'delay') await new Promise(resolve => setTimeout(resolve, 350))
      const audio = new AudioContext()
      const tone = audio.createOscillator()
      const gain = audio.createGain()
      tone.frequency.value = 440
      gain.gain.value = test.mode === 'silence' ? 0 : 0.3
      const output = audio.createMediaStreamDestination()
      tone.connect(gain); gain.connect(output); tone.start()
      const [track] = output.stream.getTracks()
      test.tracks.push(track)
      const stop = track.stop.bind(track)
      track.stop = () => { stop(); audio.close() }
      return output.stream
    } })
    window.SpeechRecognition = class {
      start() {
        test.nativeCalls++
        if (test.mode !== 'native') { this.onerror?.({error:'service-not-allowed'}); return }
        this.onstart()
        this.onresult({ results: [[{ transcript:'备用语音' }]] })
      }
      stop() { this.onend() }
      abort() { this.onend() }
    }
  }, { mode, oldWebkit })
  const stats = { uploads: [], tasks: 0, delay: 0, fail: false, status: 0 }
  await ctx.route('**/health', r => r.fulfill({ json: { status: 'ok', mode: 'mock' } }))
  await ctx.route('**/api/v1/**', async r => {
    const req = r.request()
    const key = new URL(req.url()).pathname.slice('/api/v1'.length)
    const ok = data => r.fulfill({ json: { code: 0, data } })
    if (key === '/auth/me') return ok({ id:1, menus:['portal'], name:'同事', buttons:[] })
    if (key === '/assistant/catalog') return ok({ connectors: [], runtime:{available:true,model:'本地测试'} })
    if (key === '/assistant/voice/status') { stats.status++; return ok({ available,max_seconds:max }) }
    if (key === '/assistant/voice/transcribe') {
      try {
        const request = new Request(req.url(), { method:'POST', body:req.postDataBuffer(), headers:req.headers() })
        const body = await request.formData()
        const file = body.get('file')
        const pcm = Buffer.from(await file.arrayBuffer())
        stats.uploads.push({ pcm, mime:file.type, name:file.name, files:[...body.keys()] })
        if (stats.delay) await sleep(stats.delay)
        if (stats.fail) return r.fulfill({status:503, json:{code:50301, message:'本次转写暂时不可用'}})
        return await ok({text:'核对本月回款'})
      } catch (error) { errors.push(error.message); return r.abort() }
    }
    if (key === '/assistant/tasks' && req.method() === 'POST') stats.tasks++
    if (key === '/assistant/sessions' || key === '/assistant/tasks') return ok([])
    return ok({items:[],total:0})
  })
  const page = await ctx.newPage()
  page.on('pageerror', e => errors.push(e.message))
  page.setDefaultTimeout(6000)
  const loaded = page.waitForResponse(r => r.url().endsWith('/assistant/voice/status'))
  await page.goto(web + (drawer ? '/account' : '/xiaoju'))
  if (drawer) await page.locator('.xj-copilot-btn').click()
  const btn = name => page.getByRole('button', {name,exact:true})
  const field = page.getByLabel('向小聚描述需求')
  await field.waitFor()
  await loaded
  assert.ok(stats.status > 0)
  const start = async () => { await btn('开始语音输入').click() }
  const record = async () => { await start(); await btn('完成语音').waitFor(); await page.waitForTimeout(630) }
  const tracked = () => page.evaluate(() => ({ native:window.mockAudio.nativeCalls, live:window.mockAudio.tracks.filter(t=>t.readyState!=='ended').length }))
  const idle = async () => { await btn('开始语音输入').waitFor() }
  const layout = () => page.locator('.composer').evaluate(el => [el,...el.querySelectorAll('.voice-bar,.voice-notice,.bar')].every(x=>x.scrollWidth<=x.clientWidth+1) && el.getBoundingClientRect().right<=innerWidth+1)
  return {page,ctx,stats,btn,field,start,record,tracked,idle,layout}
}

try {
  for (const [width, oldWebkit] of [[1334,false],[390,true],[320,false]]) {
    const f = await fixture({width,oldWebkit})
    await f.field.fill('原有内容')
    await f.record()
    check(await f.btn('发送需求').isDisabled() && await f.layout(), width+' 录音区显示完整，录音时不能误发')
    await f.page.screenshot({path:path.join(out,'capturing-'+width+'.png'),animations:'disabled'})
    await f.btn('完成语音').click()
    await f.idle()
    check(await f.field.inputValue() === '原有内容 核对本月回款' && f.stats.tasks === 0,width+' 转写追加且没有自动发送')
    assert.equal(f.stats.uploads.length,1)
    const {pcm,name,mime,files} = f.stats.uploads[0]
    check(files.join() === 'file' && name === 'voice.wav' && mime === 'audio/wav' &&
      pcm.toString('ascii',0,4)==='RIFF' && pcm.toString('ascii',8,16)==='WAVEfmt ' && pcm.toString('ascii',36,40)==='data' &&
      pcm.readUInt16LE(20) === 1 && pcm.readUInt16LE(22) === 1 && pcm.readUInt32LE(24) === 16000 && pcm.readUInt16LE(34) === 16 &&
      pcm.readUInt32LE(40) + 44 === pcm.length && frequency(pcm,440)>1500, width+' 收到 16 kHz PCM16 单声道 WAV，音调正确')
    const t = await f.tracked()
    check(!t.native && t.live===0,width+' 优先服务器且已释放麦克风')
    await f.ctx.close()
  }

  const denied=await fixture({width:390,mode:'denied'})
  await denied.field.fill('保留我')
  await denied.start()
  await denied.page.getByRole('alert').waitFor()
  check(await denied.page.getByText(/未获得麦克风权限/).isVisible() && await denied.layout(), '微信权限被拒显示内联引导')
  await denied.page.screenshot({path:path.join(out,'denied.png'),animations:'disabled'})
  await denied.page.getByLabel('选择录音文件').setInputFiles({name:'voice.wav',mimeType:'audio/wav',buffer:wav()})
  await denied.idle()
  const imported=denied.stats.uploads[0].pcm
  check(imported.length===32044 && frequency(imported,440)>5900 && frequency(imported,4000)<150, '录音文件多声道混音和抗混叠重采样')
  check((await denied.field.inputValue())==='保留我 核对本月回款', '录音文件也只填入当前草稿')
  await denied.start()
  await denied.page.getByRole('alert').waitFor()
  await denied.page.getByLabel('选择录音文件').setInputFiles({name:'voice.wav',mimeType:'audio/wav',buffer: wav(62,32000)})
  await denied.page.getByText(/请选择 60 秒以内的录音/).waitFor()
  check(denied.stats.uploads.length===1,'超长文件不上传')
  await denied.page.getByLabel('选择录音文件').setInputFiles(['a.wav','b.wav'].map(name=>({ name, mimeType:'audio/wav', buffer:wav() })))
  await denied.page.waitForFunction(() => [...document.querySelectorAll('textarea')].some(el=>el.value.includes('核对本月回款 核对本月回款 核对本月回款')))
  check(denied.stats.uploads.length===3, '多份录音依次转写并追加，不自动发送')
  await denied.ctx.close()

  const cancel=await fixture({ mode:'delay' })
  await cancel.start()
  await cancel.btn('取消语音输入').click()
  await cancel.page.waitForTimeout(500)
  check(!(await cancel.tracked()).live && !cancel.stats.uploads.length, '正在申请权限时取消，迟到的音轨立即停止')
  await cancel.page.evaluate(()=>{window.mockAudio.mode='silence'})
  await cancel.record()
  await cancel.btn('完成语音').click()
  await cancel.idle()
  check(await cancel.page.getByText(/没有听清语音/).isVisible() && !cancel.stats.uploads.length,'静音不上传')
  await cancel.page.evaluate(()=>{window.mockAudio.mode='normal'})
  await cancel.field.fill('已有草稿')
  await cancel.record()
  await cancel.btn('取消语音输入').click()
  check((await cancel.field.inputValue())==='已有草稿' && !(await cancel.tracked()).live && !cancel.stats.uploads.length, '录音取消保留原文且不上传')
  await cancel.record()
  await cancel.page.evaluate(() => window.dispatchEvent(new Event('pagehide')))
  check(!(await cancel.tracked()).live && !cancel.stats.uploads.length, '页面离开即释放麦克风')
  cancel.stats.delay=450
  await cancel.record()
  await cancel.btn('完成语音').click()
  await cancel.btn('取消语音输入').click()
  await cancel.page.waitForTimeout(550)
  check((await cancel.field.inputValue())==='已有草稿' && !cancel.stats.tasks, '取消转写后迟到的文字不回填')
  cancel.stats.delay=0;cancel.stats.fail=true
  await cancel.record()
  await cancel.btn('完成语音').click()
  await cancel.page.getByText('本次转写暂时不可用').waitFor()
  check((await cancel.field.inputValue())==='已有草稿' && !(await cancel.tracked()).live, '服务异常不丢稿、不占用麦克风')
  await cancel.ctx.close()

  const limit=await fixture({max:1})
  await limit.record()
  await limit.idle()
  check(limit.stats.uploads.length===1 && limit.stats.uploads[0].pcm.length<=32044 && !(await limit.tracked()).live, '服务端录音时长上限生效')
  await limit.record()
  await limit.page.locator('.new').click()
  await limit.page.waitForTimeout(550)
  check(limit.stats.uploads.length===1 && !(await limit.tracked()).live,'切换新对话停止录音')
  await limit.ctx.close()

  const drawer=await fixture({drawer:true})
  await drawer.record()
  await drawer.btn('关闭小聚副驾').click()
  check(!(await drawer.tracked()).live && !drawer.stats.uploads.length, '关闭抽屉停止录音且不上传')
  await drawer.ctx.close()

  const native=await fixture({available:false,mode:'native'})
  await native.record()
  await native.btn('完成语音').click()
  check((await native.field.inputValue())==='备用语音' && !native.stats.uploads.length, '服务器不可用时可使用浏览器听写')
  await native.page.evaluate(()=>{window.mockAudio.mode='blocked'})
  for (let i=0;i<2;i++){
    await native.start()
    await native.page.getByRole('alert').waitFor()
    await native.idle()
  }
  check((await native.tracked()).native===3,'浏览器禁用语音识别服务时可重试')
  await native.ctx.close()
  check(!errors.length,'无脚本错误 '+errors.join(','))
} finally {
  await browser.close()
}
console.log('PASS',checks,'checks')
