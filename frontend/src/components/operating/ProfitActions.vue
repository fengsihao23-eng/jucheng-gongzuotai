<template>
  <Teleport to="body">
    <div v-if="menu" class="menu-mask" @pointerdown.self="menu = null" @contextmenu.self.prevent="menu = null"
      @keydown.esc.prevent="menu = null" @keydown.tab.prevent="menu = null">
      <div class="row-menu" role="menu" aria-label="项目利润操作" :style="{ top: menu.y + 'px', left: menu.x + 'px' }">
        <button ref="first" role="menuitem" @click="choose(menu.row, 'archive')"><el-icon><FolderOpened /></el-icon>归档入历史项目报表</button>
        <button class="danger" role="menuitem" @click="choose(menu.row, 'remove')"><el-icon><Delete /></el-icon>删除</button>
      </div>
    </div>
  </Teleport>
  <el-dialog v-model="open" :title="titles[action]" width="min(450px, 94vw)" align-center append-to-body
    :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy" destroy-on-close
    @opened="input?.focus()" @closed="password = ''; error = ''">
    <div class="project"><b>{{ selected?.name }}</b><small>{{ selected?.group_codes?.join('、') || selected?.project_code }}</small></div>
    <p v-if="action === 'archive'">将 {{ period }} 的利润数据存入历史项目报表，并从当前利润表及汇总中移出。可在历史列表中恢复。</p>
    <p v-else-if="action === 'remove'">从项目利润表移除，保留项目台账、合同和凭证。可在历史项目报表的“已删除”中恢复。</p>
    <p v-else>恢复到项目利润表，按所选统计周重新计算收支和毛利。</p>
    <el-form label-position="top" @submit.prevent="submit">
      <el-form-item label="操作密码" :error="error">
        <el-input v-model="password" ref="input" aria-label="操作密码" placeholder="请输入工作台删除密码" maxlength="128"
          type="password" autocomplete="off" show-password :disabled="busy" @input="error = ''" />
      </el-form-item>
    </el-form>
    <template #footer>
      <el-button :disabled="busy" @click="open = false">取消</el-button>
      <el-button :type="action === 'remove' ? 'danger' : 'primary'" :loading="busy" :disabled="!password" @click="submit">
        {{ labels[action] }}
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { nextTick, ref } from 'vue'
import { Delete, FolderOpened } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'

const props = defineProps({ week: String })
const menu = ref(null), first = ref(null), input = ref(null), open = ref(false), selected = ref(null)
const busy = ref(false), password = ref(''), action = ref('archive'), period = ref(''), error = ref('')
const titles = { archive: '归档入历史项目报表', remove: '删除利润表项目', restore: '恢复项目' }
const labels = { archive: '确认归档', remove: '确认删除', restore: '确认恢复' }
const success = { archive: '已归档到历史项目报表', remove: '已从项目利润表删除', restore: '已恢复到项目利润表' }
function show(row, event) {
  if (!row.can_manage) return
  event.preventDefault()
  event.stopPropagation()
  const rect = event.currentTarget?.getBoundingClientRect()
  menu.value = { row, x: Math.max(8, Math.min(event.clientX || rect?.left || 8, innerWidth - 214)),
    y: Math.max(8, Math.min(event.clientY || rect?.bottom || 8, innerHeight - 108)) }
  nextTick(() => first.value?.focus())
}
function choose(row, mode) {
  menu.value = null
  selected.value = row
  period.value = row.archive_week || props.week
  action.value = mode
  error.value = password.value = ''
  open.value = true
}
async function submit() {
  if (!password.value || busy.value) return
  busy.value = true
  try {
    const row = selected.value
    await api.post('/reports/profit/' + encodeURIComponent(row.project_code) + '/position',
      { action: action.value, password: password.value, week: period.value, revision: row.revision }, { silent: true })
    open.value = false
    ElMessage.success(success[action.value])
    announceBusinessChange()
  } catch (err) { error.value = err.message; input.value?.focus() }
  finally { busy.value = false; password.value = '' }
}
defineExpose({ show, choose })
</script>

<style scoped>
.menu-mask { position: fixed; inset: 0; z-index: 4000; }
.row-menu { position: fixed; width: 206px; padding: 5px; background: white; border: 1px solid var(--jc-line); box-shadow: var(--jc-shadow-pop); border-radius: 9px; }
.row-menu button { display: flex; align-items: center; gap: 8px; padding: 10px; width: 100%; background: transparent; border: 0; color: var(--jc-ink); font: inherit; cursor: pointer; border-radius: 5px; }
.row-menu button:hover, .row-menu button:focus { background: var(--jc-brand-50); outline: none; }
.row-menu button.danger { color: var(--jc-down); }
.project { display: grid; gap: 6px; padding: 12px; background: var(--jc-surface-2); border-radius: 8px; }
small { color: var(--jc-ink-3); }
p { line-height: 1.65; }
</style>
