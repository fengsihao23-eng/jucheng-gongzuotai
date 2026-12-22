import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'

const authorize = new Set(['unbound', 'expired', 'identity_mismatch'])
const trusted = ['work.weixin.qq.com', 'open.work.weixin.qq.com']
const documents = ['doc.weixin.qq.com', 'drive.weixin.qq.com', 'page.weixin.qq.com']
export function verifiedLink(value, document = false) {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password && !url.port &&
      (document ? documents : trusted).includes(url.hostname) ? url.href : ''
  } catch { return '' }
}

// 每次打开都先问服务端；已连通直接进入选择器。旧请求不能启动新轮询或恢复上个账号的内容。
export function useWecomAuthorization({ onReady, onClose }) {
  const auth = useAuth()
  const visible = ref(false), phase = ref('closed'), qr = ref(''), href = ref('')
  const message = ref(''), countdown = ref(0), authorizing = ref(false)
  const active = computed(() => phase.value === 'ready')
  let owner, revision, session, controller, timer, clock, polling = false
  const current = signal => visible.value && controller?.signal === signal && !signal.aborted && !sessionChanged()
    && auth.profile?.id === owner && auth.profile?.permission_revision === revision
  function stop() {
    clearTimeout(timer)
    clearInterval(clock)
    polling = false
    if (qr.value) URL.revokeObjectURL(qr.value)
    qr.value = href.value = ''
  }
  function detach() {
    const id = session
    session = ''
    stop()
    if (id && owner === auth.profile?.id && !sessionChanged()) {
      api.del('/wecom-personal/bind/' + encodeURIComponent(id), null, { silent: true }).catch(() => {})
    }
  }
  function close() {
    controller?.abort()
    detach()
    authorizing.value = false
    phase.value = 'closed'
    message.value = ''
    onClose()
  }
  function fail(e) {
    phase.value = 'error'
    message.value = e.message || '暂时无法连接企业微信，请稍后重试。'
    stop()
  }
  function rotate() {
    controller?.abort()
    controller = new AbortController()
    return controller.signal
  }
  async function inspect(signal, afterScan = false) {
    phase.value = 'checking'
    message.value = '正在核对本人的企业微信授权…'
    const info = await api.get('/imports/wecom/status', null, { silent: true, signal })
    if (!current(signal)) return
    if (info.requires_password_change || info.binding_state === 'password_required') {
      phase.value = 'password'
      message.value = info.message || '请先在个人中心修改密码。'
    } else if (info.available && (!info.binding_state || info.binding_state === 'ready')) {
      phase.value = 'ready'
      message.value = ''
      await onReady(info, afterScan)
    } else if (!afterScan && (authorize.has(info.binding_state) || (!info.binding_state && info.configured === false))) {
      await requestQr(signal)
    } else fail({ message: info.message || '企业微信个人连接暂不可用，请稍后重试。' })
  }
  async function poll(signal) {
    if (!current(signal) || !session || polling) return
    polling = true
    clearTimeout(timer)
    try {
      const state = await api.get('/wecom-personal/bind/' + encodeURIComponent(session), null, { signal, silent: true })
      if (!current(signal)) return
      if (state.state === 'ready') {
        session = ''
        stop()
        await inspect(signal, true)
        return
      }
      if (state.state !== 'pending' || countdown.value <= 0) {
        session = ''
        stop()
        phase.value = 'expired'
        message.value = state.message || '二维码已失效，请重新获取。'
        return
      }
      message.value = ''
    } catch (e) {
      if (!current(signal)) return
      if (!session || countdown.value <= 0 || [40301, 40401].includes(e.code)) return fail(e)
      message.value = '连接暂时中断，正在重新检查扫码结果。'
    } finally { if (current(signal)) polling = false }
    if (current(signal) && session) timer = setTimeout(() => poll(signal), 2200)
  }
  async function requestQr(signal) {
    phase.value = 'checking'
    message.value = '正在获取本人授权二维码…'
    const result = await api.post('/wecom-personal/bind', null, { signal, silent: true })
    if (!current(signal)) return
    if (result.state === 'ready') return inspect(signal, true)
    if (result.state !== 'pending' || !result.session_id) return fail(result)
    session = result.session_id
    href.value = verifiedLink(result.link)
    const tick = () => { countdown.value = Math.max(0, Math.ceil(result.expires_at - Date.now() / 1000)) }
    tick()
    if (countdown.value > 0) {
      try {
        const picture = await api.get('/wecom-personal/bind/' + encodeURIComponent(session) + '/qr', null,
          { responseType: 'blob', signal, silent: true })
        if (!current(signal)) return
        qr.value = URL.createObjectURL(picture.data)
      } catch (e) {
        if (!current(signal)) return
        if (e.code === 40401) { session = ''; return inspect(signal, true) }
        throw e
      }
    }
    phase.value = 'pending'
    message.value = ''
    clock = setInterval(() => {
      tick()
      if (!countdown.value) poll(signal)
    }, 1000)
    timer = setTimeout(() => poll(signal), 1100)
  }
  async function check() {
    if (!visible.value || authorizing.value) return
    authorizing.value = true
    const signal = rotate()
    detach()
    try { await inspect(signal) }
    catch (e) { if (current(signal)) fail(e) }
    finally { if (current(signal)) authorizing.value = false }
  }
  function open() {
    if (visible.value) return
    owner = auth.profile?.id
    revision = auth.profile?.permission_revision
    visible.value = true
    check()
  }
  function checkNow() {
    if (phase.value === 'pending') poll(controller.signal)
  }
  watch(visible, value => { if (!value) close() }, { flush: 'sync' })
  watch(() => [auth.profile?.id, auth.profile?.permission_revision], () => {
    if (visible.value && !current(controller.signal)) visible.value = false
  }, { flush: 'sync' })
  onBeforeUnmount(() => { visible.value = false; if (controller && !controller.signal.aborted) close() })
  return { visible, phase, active, qr, href, countdown, message, authorizing, open, check, checkNow }
}
