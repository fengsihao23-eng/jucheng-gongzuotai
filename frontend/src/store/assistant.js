import { defineStore } from 'pinia'
import router from '@/router'
import { useAuth } from '@/store/auth'

// 小聚支持双形态入口：全局侧滑副驾抽屉（openDrawer）与独立全屏工作台（/xiaoju，open / openDraft）。
export const useAssistant = defineStore('assistant', {
  state: () => ({
    initialMessage: '',
    initialDraft: '',
    activeTaskId: '',
    drawerOpen: false,
    drawerPrompt: '',
    draftTransfer: null,
  }),
  getters: {
    available: () => useAuth().canUseXiaoju,
  },
  actions: {
    open(message = '') {
      this.drawerOpen = false
      this.draftTransfer = null
      this.initialMessage = message
      this.initialDraft = ''
      const from = router.currentRoute.value
      router.push({ name: 'xiaoju', query: from.name && from.name !== 'xiaoju' ? { from: from.fullPath } : {} })
    },
    openDraft(message) {
      this.open()
      this.initialDraft = message
    },
    openDrawer(prompt = '') {
      this.drawerPrompt = prompt
      this.drawerOpen = true
    },
    closeDrawer() {
      this.drawerOpen = false
    },
  },
})
