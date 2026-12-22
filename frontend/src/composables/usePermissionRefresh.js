import { onBeforeUnmount, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAssistant } from '@/store/assistant'
import { useAuth } from '@/store/auth'
import { getToken, sessionChanged, sessionKey } from '@/api/client'
import { ElMessage, ElMessageBox } from 'element-plus'
import { deletionMenu, deletionRequest } from './useRecordDeletion'

const storageKey = 'jc-permission-change'

export function announcePermissionChange(userId) {
  const value = { userId, at: Date.now(), nonce: Math.random() }
  window.dispatchEvent(new CustomEvent('permissions-saved', { detail: value }))
  try { localStorage.setItem(storageKey, JSON.stringify(value)) } catch { /* Periodic refresh still applies. */ }
}

export function usePermissionRefresh() {
  const auth = useAuth(), route = useRoute(), router = useRouter()
  const assistant = useAssistant()
  let timer, disposed = false
  function clearDialogs() {
    deletionMenu.value = deletionRequest.value = null
    ElMessageBox.close()
    ElMessage.closeAll()
  }
  function reloadSession() {
    if (disposed || (!sessionChanged() && (!auth.profile || getToken()))) return false
    disposed = true
    clearDialogs()
    window.location.reload()
    return true
  }
  async function refresh() {
    if (reloadSession()) return
    if (disposed || document.hidden || !getToken()) return
    try { await auth.fetchMe() } catch { /* Authentication errors already return to login. */ }
  }
  const foreground = () => { if (!document.hidden) refresh() }
  const saved = event => { if (!event.detail?.userId || event.detail.userId === auth.profile?.id) refresh() }
  const stored = event => {
    if (event.key === sessionKey || event.key == null || (event.key === 'jc_token' && !getToken())) reloadSession()
    else if (event.key === storageKey || event.key === 'jc_token') refresh()
  }
  watch(() => auth.profile?.id, (_, prior) => {
    if (prior) {
      clearDialogs()
      assistant.$reset()
      if (!route.meta.public && auth.profile && !auth.canOpenRoute(route)) router.replace('/403')
    }
  }, { flush: 'sync' })
  watch(() => auth.profile?.permission_revision, (value, prior) => {
    if (!value || !prior || value === prior || route.meta.public) return
    if (['imports', 'kb', 'hr'].includes(route.name)) clearDialogs()
    const keepOpen = assistant.drawerOpen && assistant.available
    assistant.$reset()
    assistant.drawerOpen = keepOpen
    if (!auth.canOpenRoute(route)) {
      router.replace('/403')
      return
    }
    window.dispatchEvent(new CustomEvent('business-data-changed'))
  })
  onMounted(() => {
    window.addEventListener('pageshow', reloadSession)
    window.addEventListener('focus', refresh)
    window.addEventListener('storage', stored)
    window.addEventListener('permissions-saved', saved)
    document.addEventListener('visibilitychange', foreground)
    timer = setInterval(foreground, 15000)
    refresh()
  })
  onBeforeUnmount(() => {
    disposed = true
    clearInterval(timer)
    window.removeEventListener('pageshow', reloadSession)
    window.removeEventListener('focus', refresh)
    window.removeEventListener('storage', stored)
    window.removeEventListener('permissions-saved', saved)
    document.removeEventListener('visibilitychange', foreground)
  })
}
