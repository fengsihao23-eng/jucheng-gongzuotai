<template>
  <section class="policy" aria-labelledby="kb-review-label">
    <div class="symbol"><el-icon><DocumentChecked /></el-icon></div>
    <div class="body">
      <strong id="kb-review-label">资料导入审批</strong>
      <div v-if="error" class="error" role="alert">{{ error }}
        <el-button v-if="!busy" link type="primary" @click="load">重试</el-button>
      </div>
      <p v-else-if="setting">{{ setting.enabled ? '新上传的知识文件按分类审核后发布。' : '新上传的知识文件按原可见范围直接发布。' }}不影响跨部门申请。</p>
      <p v-else>读取设置中…</p>
    </div>
    <div class="toggle">
      <span v-if="setting" aria-live="polite">{{ setting.enabled ? '已开启' : '已关闭' }}</span>
      <el-switch aria-label="资料导入审批" :model-value="setting?.enabled ?? false" :disabled="busy || !setting"
        :loading="busy" @change="update" />
    </div>
    <el-dialog v-model="verify" title="确认本人身份" width="min(410px, 94vw)" append-to-body
      :close-on-click-modal="false" @closed="password = ''; issue = ''">
      <p>请核验身份后{{ desired ? '开启' : '关闭' }}资料导入审批。</p>
      <el-input v-if="allowPassword" v-model="password" type="password" autocomplete="current-password"
        aria-label="核验登录密码" placeholder="当前账号的登录密码" @keyup.enter="authorize" />
      <p v-if="issue" role="alert" class="error">{{ issue }}</p>
      <template #footer>
        <el-button :disabled="busy" @click="loginAgain">重新登录</el-button>
        <el-button v-if="allowPassword" type="primary" :loading="busy" :disabled="!password" @click="authorize">核验并保存</el-button>
      </template>
    </el-dialog>
  </section>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { DocumentChecked } from '@element-plus/icons-vue'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'

const path = '/admin/kb-import-review'
const auth = useAuth()
const owner = auth.profile?.id, epoch = auth.sessionEpoch
const setting = ref(null), error = ref(''), busy = ref(false)
const desired = ref(false), verify = ref(false), allowPassword = ref(false), password = ref(''), issue = ref('')
const controller = new AbortController()
const options = {silent:true, signal:controller.signal}
const valid = () => !controller.signal.aborted && !sessionChanged() && owner === auth.profile?.id &&
  epoch === auth.sessionEpoch && auth.profile?.is_admin && auth.profile?.is_system_manager

async function load() {
  if (!valid() || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const value = await api.get(path, {}, options)
    if (valid()) setting.value = value
  } catch (e) {
    if (valid()) { setting.value = null; error.value = e.message || '读取设置失败' }
  } finally { busy.value = false }
}
async function update(enabled) {
  if (!valid() || busy.value || !setting.value) return
  desired.value = enabled
  busy.value = true
  error.value = ''
  try {
    const value = await api.put(path, { enabled, version: setting.value.version }, options)
    if (valid()) setting.value = value
  } catch (e) {
    if (!valid()) return
    if (e.data?.requires_reauthentication) {
      allowPassword.value = Boolean(e.data.password_available)
      verify.value = true
    } else {
      setting.value = null
      error.value = e.message || '未确认保存结果，请重新读取'
    }
  } finally { busy.value = false }
}
async function authorize() {
  if (!valid() || busy.value || !password.value) return
  busy.value = true
  issue.value = ''
  try {
    await api.post('/auth/verify-password', {password:password.value}, options)
  } catch (e) {
    issue.value = e.message
    return
  } finally { password.value = ''; busy.value = false }
  if (!valid()) return
  verify.value = false
  await update(desired.value)
}
function loginAgain() { window.location.assign('/login?redirect=' + encodeURIComponent('/admin?tab=users')) }
onMounted(load)
onBeforeUnmount(() => { controller.abort(); password.value = '' })
</script>

<style scoped>
.policy,.toggle,.symbol {display:flex;align-items:center}
.policy {gap:13px;background:white;border:1px solid var(--jc-line);border-radius:12px;padding:14px 18px;margin-bottom:16px}
.symbol {border-radius:10px;background:var(--jc-brand-50);color:var(--jc-brand);font-size:21px;padding:10px}
.body {flex:1;min-width:0;font-size:15px}
.body p,.error,.toggle {font-size:13px;color:var(--jc-muted,#64748b)}
.body p {margin:5px 0 0;line-height:1.6}
.toggle {gap:10px;flex:none}
.error {color:#a7352d}
@media(max-width:560px){.symbol{display:none}.policy{padding:13px}.toggle{gap:3px;flex-direction:column-reverse}}
</style>
