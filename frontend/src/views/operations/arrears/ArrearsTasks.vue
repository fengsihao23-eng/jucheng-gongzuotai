<template>
  <div>
    <div class="jc-ar-head">
      <div>
        <div class="jc-ar-crumb">运营项目 › 项目总览 › 一键报警 › 欠款维护 › {{ title }}</div>
        <h1 class="jc-ar-title">{{ title }}</h1>
        <p class="jc-ar-subtitle">共用一套任务集按运营商标记过滤；右键卡片弹出编辑 / 删除菜单，操作需通过删除密码验证</p>
      </div>
    </div>

    <ArrearsActions page="E" :op="op" @new-task="openCreate" />

    <div class="jc-ar-info-bar">
      <div class="jc-ar-info-left"><span class="jc-ar-info-dot"></span>{{ operatorLabel }}催收任务 · 共 <b>{{ state.tasks.items.length }}</b> 个任务</div>
      <div>任务数据来自企微源文件只读快照 · 改动只在企微源头文件 · 系统不可修改 · 多个任务共用同一份文件 · 最近检查 {{ checkedAt }}</div>
    </div>

    <div v-loading="state.tasks.loading">
      <div v-if="state.tasks.items.length" class="jc-ar-task-list">
        <div v-for="task in state.tasks.items" :key="task.id" class="jc-ar-task-card" role="button" tabindex="0"
             :aria-label="`${task.title}，进入数据表选择`" @click="openTask(task)"
             @keyup.enter="openTask(task)" @contextmenu.prevent="onContextMenu($event, task)">
          <div class="jc-ar-task-title">{{ task.title }}</div>
          <div class="jc-ar-task-subtitle">{{ task.subtitle }}</div>
        </div>
      </div>
      <el-empty v-else-if="!state.tasks.loading" description="暂无符合条件的记录" :image-size="80" />
    </div>

    <!-- 右键菜单：所有可进入本页的用户都能弹出；真正的安全边界是服务端删除密码校验 -->
    <div v-if="menu.open" class="ctx-mask" @click="menu.open = false" @contextmenu.prevent="menu.open = false">
      <div class="ctx-menu" :style="{ left: menu.x + 'px', top: menu.y + 'px' }"
           @click.stop @contextmenu.prevent.stop>
        <div class="ctx-title">{{ menu.task?.title }}</div>
        <button type="button" class="ctx-item" @click="startEdit">编辑</button>
        <button type="button" class="ctx-item danger" @click="startDelete">删除</button>
      </div>
    </div>

    <!-- 删除：请求体仅 {"password":"..."}，由组件内部 api.del 发出 -->
    <PasswordDeleteDialog v-model="deleteOpen" title="删除催收任务" :name="menu.task?.title"
                          :endpoint="deleteEndpoint" :description="deleteHint" @deleted="onDeleted" />
    <!-- 编辑验证：复用同一组件，perform 优先于 endpoint；通过后打开预填表单 -->
    <PasswordDeleteDialog v-model="verifyOpen" title="验证身份" confirm-label="验证并编辑"
                          :description="editHint" :perform="performEditVerify" @deleted="onEditVerified" />

    <ArrearsTaskForm v-model="formOpen" :op="op" :initial="editingTask" :password="editPassword" @saved="onSaved" />
  </div>
</template>

<script setup>
import { computed, inject, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { datetime } from '@/utils/format'
import PasswordDeleteDialog from '../PasswordDeleteDialog.vue'
import ArrearsTaskForm from './ArrearsTaskForm.vue'
import ArrearsActions from './ArrearsActions.vue'
import { arrearsApi } from './useArrears'

const props = defineProps({ op: { type: String, default: 'telecom' } })
const emit = defineEmits(['navigate'])
const ctx = inject('arrearsWorkspace')
const { state } = ctx

const title = computed(() => (props.op === 'mobile' ? '移动催收进度' : '电信催收进度'))
const operatorLabel = computed(() => (props.op === 'mobile' ? '移动' : '电信'))
const checkedAt = computed(() => state.ui.status?.checked_at ? datetime(state.ui.status.checked_at) : '—')
// 删除密码是全站共用的独立口令（不是登录账号密码），由管理员在「系统管理 → 删除密码」查看/修改。
const deleteHint = computed(() => (
  `确认删除「${menu.task?.title || ''}」？删除后从列表移除，历史记录保留供追溯。` +
  ' 请输入全站共用的「删除密码」（不是登录账号密码，可在「系统管理 → 删除密码」查看或修改）。'
))
const editHint = ('编辑催收任务需先验证身份：请输入全站共用的「删除密码」' +
  '（不是登录账号密码，可在「系统管理 → 删除密码」查看或修改），验证通过后可修改任务。')
const menu = reactive({ open: false, x: 0, y: 0, task: null })
const deleteOpen = ref(false), verifyOpen = ref(false), formOpen = ref(false)
const editingTask = ref(null), editPassword = ref('')
const deleteEndpoint = computed(() => menu.task ? `/arrears/tasks/${menu.task.id}` : '')

function openTask(task) {
  emit('navigate', { page: 'G', op: props.op, taskId: task.id })
}

/** 右键菜单对所有进入本页的用户开放；权限闸口不放在前端（PRD §5.5-4：隐藏不作安全边界）。 */
function onContextMenu(event, task) {
  menu.task = task
  menu.x = Math.max(8, Math.min(event.clientX, window.innerWidth - 180))
  menu.y = Math.max(8, Math.min(event.clientY, window.innerHeight - 120))
  menu.open = true
}

function onKeydown(event) {
  if (event.key === 'Escape') menu.open = false
}
onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

function openCreate() {
  editingTask.value = null
  editPassword.value = ''
  formOpen.value = true
}

function startEdit() {
  menu.open = false
  verifyOpen.value = true
}

function startDelete() {
  menu.open = false
  deleteOpen.value = true
}

/** 编辑验证：请求体仅 password；把 password 随结果带出，供保存时二次验证使用。 */
async function performEditVerify(password) {
  if (!menu.task) throw new Error('任务不存在')
  const result = await arrearsApi.verifyEdit(menu.task.id, password)
  return { ...result, password }
}

function onEditVerified(result) {
  editPassword.value = result?.password || ''
  editingTask.value = result?.task || null
  formOpen.value = true
}

function onDeleted() {
  ctx.refresh()
}

function onSaved() {
  editPassword.value = ''
  editingTask.value = null
  ctx.refresh()
}
</script>
