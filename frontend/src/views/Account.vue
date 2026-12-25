<template>
  <div class="jc-page">
    <PageHeader eyebrow="个人" title="个人中心" desc="账号信息、我的审批、我的报销与 WorkBuddy 令牌。" />
    <div class="jc-grid c3">
      <Panel title="账号信息">
        <el-descriptions :column="1" size="small">
          <el-descriptions-item label="姓名">{{ p.name }}</el-descriptions-item>
          <el-descriptions-item label="企微账号"><span class="jc-mono">{{ p.userid }}</span></el-descriptions-item>
          <el-descriptions-item label="部门">{{ p.dept_name }}</el-descriptions-item>
          <el-descriptions-item label="职位">{{ p.position }}</el-descriptions-item>
          <el-descriptions-item label="角色">{{ p.roles?.map((r) => r.name).join('、') }}</el-descriptions-item>
          <el-descriptions-item label="数据范围">{{ { self: '本人', dept: '本部门', all: '全公司' }[p.data_scope] }}</el-descriptions-item>
          <el-descriptions-item v-if="auth.hasMenu('mcp')" label="MCP 令牌">{{ p.mcp_token_hint ? '尾号 ' + p.mcp_token_hint : '未生成' }}
            <router-link to="/workbuddy" style="margin-left: 8px">管理</router-link></el-descriptions-item>
        </el-descriptions>
      </Panel>
      <Panel title="修改密码">
        <el-form label-position="top" @submit.prevent>
          <el-form-item label="原密码"><el-input v-model="pw.old_password" type="password" show-password /></el-form-item>
          <el-form-item label="新密码（至少 8 位）"><el-input v-model="pw.new_password" type="password" show-password /></el-form-item>
          <el-button type="primary" @click="changePw">保存</el-button>
        </el-form>
      </Panel>
      <Panel title="员工自助答疑" sub="考勤、年假、社保、请假规则">
        <p class="jc-muted jc-small">问题会结合企业知识库与你本人的考勤、年假数据回答，并附出处。</p>
        <el-button type="primary" plain @click="qa = true">开始提问</el-button>
      </Panel>
    </div>
    <Panel class="mt-16" title="我的企业微信数据" sub="企业与员工身份核验通过后，可同步本人待办与日程。">
      <div class="jc-row between wrap">
        <p class="jc-muted jc-small" role="status">{{ syncNote }}</p>
        <div class="jc-row wrap">
          <el-button size="small" :loading="syncing" :disabled="!syncAllowed" @click="runSync">立即同步</el-button>
          <WecomImport v-if="!syncAllowed && assistant.available" v-slot="{ open }" destination="connect" @connected="loadSync" @blocked="clearSync">
            <el-button size="small" type="primary" :disabled="checking" @click="open">核对个人连接</el-button>
          </WecomImport>
        </div>
      </div>
      <el-table v-if="syncAllowed" :data="syncItems" size="small" empty-text="暂无同步数据">
        <el-table-column label="类型" width="80"><template #default="{ row }">{{ row.service === 'todo' ? '待办' : '日程' }}</template></el-table-column>
        <el-table-column label="标题" min-width="220" prop="title" />
        <el-table-column label="时间" width="170"><template #default="{ row }">{{ datetime(row.starts_at || row.ends_at) }}</template></el-table-column>
        <el-table-column label="状态" width="110"><template #default="{ row }">{{ row.status || '—' }}</template></el-table-column>
      </el-table>
    </Panel>
    <Panel class="mt-16" title="我的审批" sub="我在企业微信提交的合同/报销/商机审批及自动登记结果" :padding="false">
      <el-alert v-if="approvalsError" :title="approvalsError" type="warning" :closable="false" />
      <el-table v-else :data="approvals">
        <el-table-column label="审批单号" width="170"><template #default="{ row }"><span class="jc-mono">{{ row.sp_no }}</span></template></el-table-column>
        <el-table-column label="类型" width="110" prop="type" />
        <el-table-column label="事项" min-width="220" prop="subject" />
        <el-table-column label="金额" width="130" align="right"><template #default="{ row }">{{ row.amount ? money(row.amount) : '—' }}</template></el-table-column>
        <el-table-column label="审批状态" width="100" prop="status" />
        <el-table-column label="台账登记" width="140"><template #default="{ row }">{{ row.register }} <span class="jc-mono jc-muted">{{ row.target }}</span></template></el-table-column>
        <el-table-column label="提交时间" width="150"><template #default="{ row }">{{ datetime(row.apply_time) }}</template></el-table-column>
      </el-table>
    </Panel>
    <component :is="HrQa" v-if="HrQa" v-model="qa" />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, shallowRef } from 'vue'
import { ElMessage } from 'element-plus'
import api from '@/api/client'
import { useAssistant } from '@/store/assistant'
import { useAuth } from '@/store/auth'
import { datetime, money } from '@/utils/format'
import WecomImport from '@/components/WecomImport.vue'
import { connectionMessage, verifiedConnection } from '@/composables/useWecomAuthorization'

const auth = useAuth()
const assistant = useAssistant()
const p = computed(() => auth.profile || {})
const pw = reactive({ old_password: '', new_password: '' })
const approvals = ref([]), approvalsError = ref('')
const qa = ref(false)
const HrQa = shallowRef(null)
const sync = ref({})
const checking = ref(true)
const syncAllowed = computed(() => !checking.value && sync.value.bound === true && verifiedConnection(sync.value))
const syncItems = ref([])
const syncing = ref(false)
const syncNote = computed(() => {
  if (checking.value) return '正在核对企业与员工身份…'
  if (!syncAllowed.value) return connectionMessage(sync.value) || '请核对企业微信个人连接后重试。'
  const total = (sync.value.counts || []).reduce((sum, item) => sum + item.items, 0)
  const failures = (sync.value.counts || []).filter(item => item.last_result === 'failed')
  if (failures.length) return `已绑定 · ${failures.map(item => item.name).join('、')}最近同步失败，当前仅显示已保存记录。请核对个人连接的授权后重试。`
  if (!sync.value.last_sync_at) return '已绑定 · 尚无成功同步记录'
  const last = datetime(sync.value.last_sync_at)
  return `已同步 ${total} 条${last && last !== '—' ? ' · 上次 ' + last : ''} · 每 2 小时自动刷新`
})

let version = 0
function clearSync(info = {}) {
  sync.value = { ...info, bound: false }
  syncItems.value = []
}
async function loadSync(run = false) {
  const request = ++version
  checking.value = true
  clearSync()
  try {
    const info = await api.get('/imports/wecom/status', null, { silent: true })
    if (request !== version) return
    if (!verifiedConnection(info)) return clearSync(info)
    let outcome
    if (run === true) {
      const result = await api.post('/wecom-personal/sync/run', null, { silent: true })
      if (request !== version) return
      if (result.skipped) return clearSync(result)
      outcome = result.outcome
    }
    const data = await api.get('/wecom-personal/sync/items', null, { silent: true })
    if (request !== version) return
    if (!verifiedConnection(data.status) || !data.status.bound) return clearSync(data.status)
    sync.value = data.status
    syncItems.value = data.items || []
    if (outcome === 'success') ElMessage.success('本人待办和日程已同步')
    else if (outcome === 'partial') ElMessage.warning('部分资料未同步，请查看待办和日程状态')
    else if (run === true) ElMessage.warning('同步未完成，已保留此前的资料')
  } catch (e) { if (request === version) clearSync(e.data) }
  finally { if (request === version) checking.value = false }
}
async function runSync() {
  if (!syncAllowed.value || syncing.value) return
  syncing.value = true
  try { await loadSync(true) } finally { syncing.value = false }
}
onBeforeUnmount(() => { version++; clearSync() })

async function changePw() {
  await api.post('/auth/password', pw)
  ElMessage.success('密码已更新')
  pw.old_password = pw.new_password = ''
}
onMounted(() => {
  api.get('/account/approvals', null, { silent: true })
    .then(result => { approvals.value = result.items })
    .catch(error => { approvalsError.value = error.message || '暂时无法加载我的审批' })
  loadSync()
  import('@/components/HrQaDialog.vue')
    .then(module => { HrQa.value = module.default })
    .catch(() => { ElMessage.warning('员工答疑暂时无法打开') })
})
</script>
