import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'

const explanations = {
  directory_unavailable: '本站暂未开通企业通讯录核验，个人企微连接已暂停。工作台登录不受影响。',
  identity_mismatch: '扫码的企业或员工身份与当前工作台账号不一致。请切换到本人所在企业后重新扫码。',
  identity_unverified: '无法核实企业和员工身份，本次未连接。请使用当前工作台账号对应的企业微信重新扫码。',
  expired: '企业微信授权已过期，请重新扫码。',
  unbound: '尚未绑定本人企业微信。',
  password_required: '请先在个人中心修改密码，再连接本人企业微信。',
  unavailable: '企业微信暂时不可用，请稍后重试。',
}
const retryable = new Set(['identity_mismatch', 'identity_unverified', 'expired', 'unbound'])
export function verifiedConnection(info) {
  return info?.available === true && info.identity_verified === true &&
    (!info.binding_state || info.binding_state === 'ready') && !info.requires_password_change
}
export function connectionState(info) {
  if (info?.requires_password_change) return 'password_required'
  if (Object.hasOwn(explanations, info?.binding_state)) return info.binding_state
  if (verifiedConnection(info)) return 'ready'
  return info?.available || info?.binding_state === 'ready' ? 'identity_unverified' : 'unavailable'
}
export function connectionMessage(info) { return explanations[connectionState(info)] || '' }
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
export function useWecomAuthorization({ onReady, onClose, onBlocked }) {
  const auth = useAuth()
  const visible = ref(false), phase = ref('closed'), qr = ref(''), href = ref('')
  const message = ref(''), countdown = ref(0), authorizing = ref(false)
  const rejection = ref('')
  const active = computed(() => phase.value === 'ready')
  let owner, revision, session, controller, timer, clock, polling = false
  const current = signal => visible.value && signal && controller?.signal === signal && !signal.aborted && !sessionChanged()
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
    rejection.value = ''
    message.value = ''
    onClose()
  }
  function deny(info, fallback = '') {
    stop()
    const reason = connectionState(info)
    rejection.value = reason
    const blocked = { available: false, identity_verified: false, binding_state: reason }
    phase.value = reason === 'password_required' ? 'password' : retryable.has(reason) ? 'rejected' : 'error'
    message.value = fallback || connectionMessage(blocked)
    onBlocked?.(blocked)
  }
  function fail(e) {
    deny(e.data, !e.code ? '网络异常，请检查连接后重试。' : '')
  }
  function rotate() {
    controller?.abort()
    controller = new AbortController()
    return controller.signal
  }
  async function inspect(signal, { scanned = false, manual = false } = {}) {
    phase.value = 'checking'
    message.value = '正在核对本人的企业微信授权…'
    const info = await api.get('/imports/wecom/status', null, { silent: true, signal })
    if (!current(signal)) return
    if (verifiedConnection(info)) {
      rejection.value = ''
      phase.value = 'ready'
      message.value = ''
      await onReady(info)
      return
    }
    const reason = connectionState(info)
    if (!scanned && (reason === 'unbound' || (manual && retryable.has(reason)))) {
      return requestQr(signal, manual && reason === 'identity_unverified')
    }
    deny(info)
  }
  function finished(signal, result) {
    session = ''
    stop()
    // 扫码任务完成并不能证明身份通过。扫码回执与最新连接状态要同时通过核验。
    if (result.state === 'ready' && result.identity_verified === true &&
      (!result.binding_state || result.binding_state === 'ready')) {
      return inspect(signal, { scanned: true })
    }
    if (result.state === 'expired' || result.state === 'cancelled') {
      phase.value = 'expired'
      message.value = '二维码已失效，请重新获取。'
      return
    }
    if (result.binding_state && result.binding_state !== 'ready' && result.binding_state !== 'failed') return deny(result)
    deny({ binding_state: 'identity_unverified' })
  }
  async function poll(signal) {
    if (!current(signal) || !session || polling) return
    polling = true
    clearTimeout(timer)
    try {
      const state = await api.get('/wecom-personal/bind/' + encodeURIComponent(session), null, { signal, silent: true })
      if (!current(signal)) return
      if (['identity_mismatch','identity_unverified','password_required'].includes(state.binding_state)) {
        return deny(state)
      }
      if (state.state !== 'pending') {
        await finished(signal, state)
        return
      }
      if (countdown.value <= 0) {
        detach()
        phase.value = 'expired'
        message.value = '二维码已过期，请重新获取。'
        return
      }
      message.value = ''
    } catch (e) {
      if (!current(signal)) return
      if (!session || countdown.value <= 0 || e.data?.binding_state || [40301, 40401].includes(e.code)) return fail(e)
      message.value = '连接暂时中断，正在重新检查扫码结果。'
    } finally { if (current(signal)) polling = false }
    if (current(signal) && session) timer = setTimeout(() => poll(signal), 2200)
  }
  async function requestQr(signal, replace = false) {
    phase.value = 'checking'
    message.value = '正在获取本人授权二维码…'
    const result = await api.post('/wecom-personal/bind', null, { signal, silent: true,
      params: replace ? { replace: true } : undefined,
    })
    if (!current(signal)) return
    if (['identity_mismatch','identity_unverified','password_required'].includes(result.binding_state)) return deny(result)
    if (result.state !== 'pending') return finished(signal, result)
    if (!result.session_id || !Number.isFinite(result.expires_at)) return deny()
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
        if (e.code === 40401) { session = ''; return inspect(signal, { scanned: true }) }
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
  async function check(manual = false, inspectOnly = false) {
    if (!visible.value || authorizing.value) return
    authorizing.value = true
    const signal = rotate()
    detach()
    try { await inspect(signal, { manual: manual === true, scanned: inspectOnly }) }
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
  return { visible, phase, rejection, active, qr, href, countdown, message, authorizing, open, check, checkNow, deny }
}
