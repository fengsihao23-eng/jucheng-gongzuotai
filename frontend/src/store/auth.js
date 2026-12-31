import { defineStore } from 'pinia'
import api, { getToken, replaceSession, sessionRevision } from '@/api/client'

const requests = new WeakMap()

export const useAuth = defineStore('auth', {
  state: () => ({ profile: null, sessionEpoch: 0 }),
  getters: {
    loggedIn: () => !!getToken(),
    menus: (s) => new Set(s.profile?.menus || []),
    canUseXiaoju: s => Boolean(s.profile && s.profile.workbench_enabled !== false && s.profile.xiaoju_enabled !== false),
    hasDeleteGrant: (s) => s.profile?.buttons?.includes('record:delete') === true,
    canReviewStatements() {
      return this.hasSection('profit', 'review') &&
        (this.can('profit:all_statements') || this.can('cost:write') || this.can('tax:upload'))
    },
    canAccessKeyProjects: (s) => s.profile?.menus?.includes('market') || s.profile?.key_project_team === true,
    canAccessGeneralProjects: (s) => s.profile?.menus?.includes('general_projects') || s.profile?.general_project_team === true,
    canAccessProjectLedger: (s) => s.profile?.menus?.includes('projects') || s.profile?.ledger_project_team === true,
  },
  actions: {
    fetchMe() {
      const pending = requests.get(this)
      if (pending && pending.epoch === this.sessionEpoch) return pending.promise
      const epoch = this.sessionEpoch
      const promise = api.get('/auth/me', {}, { silent: true }).then(profile => {
        if (this.sessionEpoch === epoch && getToken()) this.profile = profile
        return this.profile
      }).finally(() => {
        if (requests.get(this)?.promise === promise) requests.delete(this)
      })
      requests.set(this, { epoch, promise })
      return promise
    },
    async login(username, password) {
      const r = await api.post('/auth/login', { username, password })
      replaceSession(r.token)
      this.sessionEpoch++
      this.profile = r.profile
      return r
    },
    async loginByCode(code) {
      const r = await api.post('/auth/wecom/oauth', { code })
      replaceSession(r.token)
      this.sessionEpoch++
      this.profile = r.profile
      return r
    },
    async logout() {
      const revision = sessionRevision()
      try { await api.post('/auth/logout', null, { silent: true }) } catch { /* ignore */ }
      if (sessionRevision() !== revision) return
      replaceSession(null)
      this.sessionEpoch++
      this.profile = null
    },
    can(button) {
      const b = this.profile?.buttons || []
      return b.includes('*') || b.includes(button)
    },
    canDelete(...buttons) {
      return this.hasDeleteGrant || buttons.some(button => this.can(button))
    },
    hasMenu(key) {
      return this.menus.has(key)
    },
    canOpenRoute({ meta, name }) {
      if (this.profile?.workbench_enabled === false && name !== 'forbidden') return false
      if (meta.workspace) return this.hasSection('workspace', meta.workspace)
      if (meta.section) return this.hasSection(meta.menu, meta.section)
      if (name === 'xiaoju' && !this.canUseXiaoju) return false
      if (meta.adminOnly && !this.profile?.is_admin) return false
      if (meta.keyProjects && !this.canAccessKeyProjects && !(name === 'key-project-detail' && this.hasMenu('projects'))) return false
      if (meta.anyMenu && !meta.anyMenu.some(key => this.hasMenu(key))) return false
      return !meta.menu || this.hasMenu(meta.menu) || (meta.generalProjects && this.canAccessGeneralProjects) ||
        (meta.projectLedger && this.canAccessProjectLedger) || (meta.legacyLedgerLink && this.profile?.ledger_project_team === true)
    },
    hasSection(menu, section) {
      const enabled = menu === 'workspace' ? !!this.profile && this.profile.workbench_enabled !== false : this.hasMenu(menu)
      return enabled && (!this.profile?.sections?.[menu] || this.profile.sections[menu].includes(section))
    },
  },
})
