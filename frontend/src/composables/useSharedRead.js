import { computed, ref, watch } from 'vue'
import api, { sessionChanged } from '@/api/client'

// Re-read the signed-in user's session after returning to an open protected reply.
// The service checks the exact grant and document revision on every such read.
export function useSharedRead({ messages, sessionId, taskFor, webSearch, businessEnabled }) {
  const readable = ref(true)
  const restricted = computed(() => messages.value.some(m => m.role === 'assistant' &&
    (m.shared_read_only || taskFor(m)?.shared_read_only)))
  watch([restricted, sessionId], ([active, id], old, cleanup) => {
    readable.value = true
    if (!active || !id) return
    webSearch.value = false
    businessEnabled.value = true
    let timer, controller
    async function check() {
      clearTimeout(timer)
      controller?.abort()
      if (document.hidden) { readable.value = false; return }
      controller = new AbortController()
      const signal = controller.signal
      try {
        const session = await api.get('/assistant/sessions/' + id, {}, { signal, silent:true, timeout:10000 })
        if (!signal.aborted) readable.value = !sessionChanged() && session.id === id
      } catch {
        if (!signal.aborted) readable.value = false
      } finally {
        if (!signal.aborted && !sessionChanged()) timer = setTimeout(check, 30000)
      }
    }
    timer = setTimeout(check, 30000)
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    cleanup(() => {
      clearTimeout(timer)
      controller?.abort()
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
    })
  })
  return { restricted, readable }
}
