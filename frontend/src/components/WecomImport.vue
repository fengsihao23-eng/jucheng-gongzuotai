<template>
  <div v-if="destination === 'imports'" class="wecom-entry">
    <div><b>资料在企业微信里？</b><p>选择微盘文件、在线文档或表格，预览后再保存。</p></div>
    <el-button type="primary" plain :disabled="disabled" @click="open">从企业微信导入</el-button>
  </div>
  <slot v-else-if="destination === 'connect' || smart" :open="open" />
  <button v-else type="button" class="wecom-button" :disabled="disabled" @click="open">
    <el-icon><ChatDotRound /></el-icon>从企业微信导入
  </button>
  <el-dialog v-model="visible" :title="destination === 'connect' ? '绑定我的企业微信' : smart ? '企微同步' : '从企业微信导入'"
    :width="active ? 'min(830px, 96vw)' : 'min(430px, 94vw)'" class="wecom-picker"
    append-to-body align-center destroy-on-close :close-on-click-modal="false" :close-on-press-escape="!saving"
    :show-close="!saving">
    <div v-if="!active" class="authorization">
      <template v-if="phase === 'pending'">
        <strong>请用当前工作台账号对应的企业微信扫码</strong>
        <div class="code"><img v-if="qr" :src="qr" alt="用本人企业微信扫描授权" /></div>
        <p role="status">请在手机上确认授权。企业和员工身份均核验通过后会自动继续。<br />二维码剩余 {{ countdown }} 秒</p>
        <p class="mobile">在手机上，可用另一台设备显示二维码，再用企业微信扫一扫。</p>
        <a v-if="href" :href="href" target="_blank" rel="noopener noreferrer" @click="checkLater">在手机上打开企业微信授权入口 ↗</a>
        <p v-if="message" class="warning">{{ message }}</p>
        <el-button link type="primary" @click="checkNow">已确认，检查授权</el-button>
      </template>
      <template v-else>
        <el-icon :class="{ 'is-loading': phase === 'checking' }"><Loading v-if="phase === 'checking'" /><Connection v-else /></el-icon>
        <p role="status">{{ message }}</p>
        <el-button v-if="phase === 'password'" type="primary" @click="account">先修改本人密码</el-button>
        <div v-if="phase === 'error' || phase === 'rejected' || phase === 'expired'" class="controls">
          <el-button v-if="phase === 'error' || rejection === 'identity_unverified'" type="primary"
            :loading="authorizing" @click="check(false, true)">重新核验</el-button>
          <el-button v-if="phase !== 'error'" :type="rejection === 'identity_unverified' ? 'default' : 'primary'"
            :loading="authorizing" @click="check(true)">{{ phase === 'expired' ? '重新获取二维码' : '重新扫码' }}</el-button>
        </div>
      </template>
    </div>
    <div v-else class="source-picker">
      <div class="connected"><i />已连接本人企业微信<span>·</span>{{ destinationLabel }}
        <el-button v-if="smart" link type="primary" :disabled="saving" @click="emit('records'); visible = false">查看我的导入记录</el-button>
      </div>
      <p class="tip">{{ hint }}</p>
      <el-tabs v-model="mode">
        <el-tab-pane v-if="smart" label="最近资料" name="recent" />
        <el-tab-pane label="粘贴资料链接" name="link" />
        <el-tab-pane label="搜索我的资料" name="search" />
      </el-tabs>
      <div v-if="mode === 'link'" class="search-controls">
        <el-input v-model="link" aria-label="企微资料链接" type="textarea" :autosize="{ minRows: 2, maxRows: 4 }"
          placeholder="粘贴微盘、在线文档或表格链接。可粘贴多条，每行一条。" :disabled="locked" @keydown.ctrl.enter.prevent="readLinks" />
        <el-button type="primary" :loading="busy" :disabled="locked || !link.trim()" @click="readLinks">读取预览</el-button>
      </div>
      <template v-else>
        <div class="search-controls">
          <el-select v-model="searchKind" aria-label="搜索来源" class="source-type" :disabled="locked">
            <el-option value="doc" label="在线文档与表格" /><el-option value="disk" label="微盘文件" />
          </el-select>
          <el-input v-model="keywords" aria-label="企微资料关键词" placeholder="资料名称或关键词" clearable :disabled="locked" @keyup.enter="search(false)" />
          <el-input v-if="searchKind === 'disk'" v-model="space" placeholder="共享空间名称（可选）" :disabled="locked" />
          <el-button type="primary" :loading="busy" :disabled="locked || !keywords.trim()" @click="search(false)">搜索</el-button>
        </div>
        <p v-if="mode === 'recent' && discovering" role="status" class="tip">正在获取本人的最近资料…</p>
        <div v-if="mode === 'recent' && discoverNotice" class="tip" role="status">{{ discoverNotice }}
          <el-button link type="primary" :disabled="discovering" @click="discover(false)">重试获取</el-button>
        </div>
        <p v-if="mode !== 'recent' && searchNotice" role="status" class="tip">{{ searchNotice }}</p>
        <template v-if="candidates.length">
          <table class="matches">
            <thead><tr><th>资料</th><th>类型</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="row in candidates" :key="row.id">
                <td :aria-label="row.title"><label><input v-model="chosen" type="checkbox" :value="row.id" :disabled="locked" :aria-label="'选择 ' + row.title" /><span>{{ row.title }}</span></label></td>
                <td>{{ row.kind_name }}</td>
                <td><el-button link type="primary" :disabled="locked" @click="read([row])">读取预览</el-button></td>
              </tr>
            </tbody>
          </table>
          <div class="controls">
            <el-button :disabled="!chosenItems.length || locked" @click="read(chosenItems)">读取选中的 {{ chosenItems.length }} 份</el-button>
            <el-button v-if="mode === 'recent' && recentCursor" :disabled="locked || discovering" @click="discover(true)">加载更多</el-button>
            <el-button v-if="mode !== 'recent' && nextCursor" :disabled="locked" @click="search(true)">下一页</el-button>
          </div>
        </template>
      </template>
      <p v-if="smart && automatic.size" role="status" class="tip">已选择 {{ automatic.size }} 份资料，读取后将按权限导入。表格请先确认子表。</p>
      <div v-if="error" role="alert" class="error-box">
        <p>{{ error }}</p><a v-if="verifiedLink(authUrl)" :href="verifiedLink(authUrl)" target="_blank" rel="noopener noreferrer">前往企业微信开通此项功能</a>
      </div>
      <div v-if="previews.length" class="preview-title">
        <strong>读取预览</strong>
        <span>{{ previews.length }} 份</span>
        <el-button v-if="available.length" link type="primary" :disabled="locked" @click="toggleAll">{{ allChecked ? '取消全选' : '选择可用资料' }}</el-button>
      </div>
      <div v-for="item in previews" :key="item.id" class="preview">
        <div class="title">
          <input v-if="item.state === 'ready'" v-model="picked" :value="item.id" type="checkbox" :aria-label="'选中快照 ' + item.title"
            :disabled="locked || (!picked.includes(item.id) && picked.length >= limit)" />
          <b>{{ item.title || item.kind_name || '企业微信资料' }}</b>
          <StatusPill :text="states[item.state] || item.state" :tone="item.state === 'failed' ? 'down' : item.state === 'ready' ? 'up' : 'info'" />
        </div>
        <div class="meta">
          <span v-if="item.created_at">{{ new Date(item.created_at * 1000).toLocaleString('zh-CN') }}</span>
          <a v-if="verifiedLink(item.url,true)" :href="verifiedLink(item.url,true)" target="_blank" rel="noopener noreferrer">查看企微原文 ↗</a>
        </div>
        <p v-if="reading(item)" class="tip">正在读取，本次按你的个人授权获取资料。</p>
        <p v-if="item.message">{{ item.message }}</p>
        <a v-if="verifiedLink(item.authorization_url)" :href="verifiedLink(item.authorization_url)" target="_blank" rel="noopener noreferrer">前往企业微信开通此项功能</a>
        <div v-if="item.state === 'choose_table'" class="search-controls">
          <el-select v-model="tableChoice[item.id]" placeholder="选择要读取的子表" :disabled="locked">
            <el-option v-for="table in item.tables" :key="table.id" :value="table.id" :label="(table.name || '未命名子表') + (table.rows !== undefined ? '（' + table.rows + ' 条）' : '')" />
          </el-select>
          <el-button :disabled="!tableChoice[item.id] || locked" @click="read([item], tableChoice[item.id], automatic.has(item.id))">{{ automatic.has(item.id) ? '智能导入该子表' : '读取这个子表' }}</el-button>
        </div>
        <template v-if="item.state === 'ready'">
          <p class="tip">{{ item.page_count ? '已读取 ' + item.page_count + ' 页正文' : item.row_count != null ? '子表 ' + (item.table_name || '未命名子表') + ' · 已读取 ' + item.row_count + ' 条数据' : '原件已读取' }}</p>
          <p v-if="item.preview_text" class="text-preview">{{ item.preview_text }}</p>
          <el-table v-if="item.sample_rows?.length" :data="item.sample_rows" size="small">
            <el-table-column v-for="(col, i) in item.columns" :key="i" :label="col || '列' + (i + 1)" min-width="120"><template #default="{ row }">{{ row[i] }}</template></el-table-column>
          </el-table>
          <p v-for="warning in item.warnings" :key="warning" class="warning">{{ warning }}</p>
          <el-button v-if="destination === 'imports'" type="primary" plain :disabled="locked" @click="save([item])">{{ smartUpload ? '智能导入该快照' : '确认保存到资料导入' }}</el-button>
        </template>
        <el-button v-if="item.state === 'failed'" size="small" :disabled="locked" @click="read([item])">重新读取</el-button>
        <p v-if="item.state === 'imported'" class="tip">{{ item.notice || '已保存快照，可在「我的导入」核对处理结果。' }}</p>
      </div>
    </div>
    <template #footer>
      <div class="controls">
        <p v-if="active && smart" class="auto-tip">点击智能导入后，符合条件的业务数据会直接写入。需复核的资料会单独提示。</p>
        <span v-if="active" class="selection">已选 {{ selectedCount }} / {{ limit }}</span>
        <el-button v-if="active" :loading="polling" :disabled="locked" @click="refresh">刷新读取进度</el-button>
        <el-button :disabled="saving" @click="visible = false">关闭</el-button>
        <el-button v-if="active" type="primary" :loading="saving" :disabled="!selectedCount || locked || selectedCount > limit" @click="submit">
          {{ confirmLabel }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ChatDotRound, Connection, Loading } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useRouter } from 'vue-router'
import api, { sessionChanged } from '@/api/client'
import { useAuth } from '@/store/auth'
import { useWecomAuthorization, verifiedLink } from '@/composables/useWecomAuthorization'

const props = defineProps({
  purpose: { type: String, default: '' },
  intelligent: { type: Boolean, default: true },
  autoImport: Boolean,
  destination: { type: String, default: 'imports' },
  context: String,
  disabled: Boolean,
  limit: { type: Number, default: 20 },
})
const emit = defineEmits(['connected', 'blocked', 'imported', 'attached', 'roster', 'visible', 'records'])
const router = useRouter(), auth = useAuth()
const smart = computed(() => props.destination === 'sync')
const smartUpload = computed(() => props.destination === 'imports' && props.autoImport && auth.hasMenu('imports'))
const destinationLabel = computed(() => ({ sync: '仅展示本人有权读取的资料', assistant: '添加到小聚对话', roster: '核对员工档案', imports: smartUpload.value ? '智能导入业务资料' : '保存到资料导入' })[props.destination])
const confirmLabel = computed(() => ({ sync:'智能导入', assistant: '添加到对话', roster: '预览档案变更', imports: smartUpload.value ? '智能导入所选资料' : '保存所选资料' })[props.destination])
const hint = computed(() => ({
  sync: '选择最近浏览的微盘文件，或搜索在线文档和表格。你也可以只读取预览。',
  assistant: '勾选已读取的快照加入本轮附件，可先预览和修改提问，再发送给小聚。',
  roster: '请选择登记表或表格子表。合并核对后需再次确认，才能写入员工档案。',
  imports: smartUpload.value ? '只导入本人选定的快照。核实无误的记录将直接写入，存疑项请你补充。' : props.intelligent ? '先预览，再确认保存本次读取的快照。原文后续改动不会自动覆盖台账。'
    : '智能整理暂不可用。确认保存本次快照后，可在「我的导入」手动核对资料。',
})[props.destination])
const states = { queued: '等待读取', reading: '读取中', choose_table: '请选择数据子表', ready: '读取完成，待确认', failed: '未完成', imported: '已保存快照' }
const recent = ref([]), recentCursor = ref(''), discovering = ref(false), discoverNotice = ref('')
const automatic = ref(new Set())
const mode = ref(smart.value ? 'recent' : 'link'), link = ref(''), searchKind = ref('doc'), keywords = ref(''), space = ref('')
const results = ref([]), previews = ref([]), chosen = ref([]), picked = ref([]), tableChoice = ref({})
const searchNotice = ref(''), nextCursor = ref(''), busy = ref(false), saving = ref(false), polling = ref(false)
const error = ref(''), authUrl = ref('')
const candidates = computed(() => mode.value === 'recent' ? recent.value : results.value)
const chosenItems = computed(() => candidates.value.filter(item => chosen.value.includes(item.id)))
const selectedCount = computed(() => selection.value.length + (smart.value ? chosenItems.value.length : 0))
const available = computed(() => previews.value.filter(item => item.state === 'ready'))
const selection = computed(() => available.value.filter(item => picked.value.includes(item.id)))
const allChecked = computed(() => selection.value.length >= Math.min(available.value.length, props.limit))
const locked = computed(() => props.disabled || saving.value || busy.value || polling.value)
const reading = item => ['queued','reading'].includes(item.state)
const { visible, phase, rejection, active, qr, href, countdown, message, authorizing, open, check, checkNow, deny } =
  useWecomAuthorization({ onReady: ready, onClose: close, onBlocked: info => emit('blocked', info) })
const endpoint = '/imports/wecom'
let transfer, timer, signalOwner, retry, waiting
function valid(signal) {
  return !!signal && !signal.aborted && signal === transfer?.signal && visible.value && active.value &&
    !sessionChanged() && signalOwner === auth.profile?.id && !props.disabled
}
function reset() {
  transfer?.abort()
  clearTimeout(timer)
  busy.value = saving.value = polling.value = false
  results.value = []
  recent.value = []
  automatic.value.clear()
  discoverNotice.value = recentCursor.value = ''
  discovering.value = false
  previews.value = []
  picked.value = []
  chosen.value = []
  tableChoice.value = {}
  nextCursor.value = error.value = authUrl.value = searchNotice.value = ''
}
function close() {
  reset()
  retry = null
  link.value = keywords.value = space.value = ''
  mode.value = smart.value ? 'recent' : 'link'
  searchKind.value = 'doc'
  clearTimeout(waiting)
}
function toggleAll() { picked.value = allChecked.value ? [] : available.value.slice(0, props.limit).map(item => item.id) }
function account() { visible.value = false; router.push('/account') }
function checkLater() { clearTimeout(waiting); waiting = setTimeout(checkNow, 1200) }
function ready(info) {
  emit('connected', info)
  if (props.destination === 'connect') {
    visible.value = false
    ElMessage.success('本人企业微信已连接')
    return
  }
  transfer = new AbortController()
  signalOwner = auth.profile?.id
  if (smart.value) discover(false)
  const signal = transfer.signal
  const resume = retry
  retry = null
  refresh().then(() => {
    if (resume && valid(signal)) resume()
  })
}
async function discover(more) {
  const signal = transfer?.signal
  if (!valid(signal) || discovering.value) return
  discovering.value = true
  discoverNotice.value = ''
  try {
    const data = await api.get(endpoint + '/discover', { cursor: more ? recentCursor.value : undefined }, { silent:true, signal })
    if (!valid(signal)) return
    const list = new Map((more ? recent.value : []).map(item => [item.id,item]))
    for (const item of data.items || []) list.set(item.id,item)
    recent.value = [...list.values()]
    recentCursor.value = data.has_more ? data.next_cursor : ''
    if (!recent.value.length) discoverNotice.value = '暂无最近资料，可直接搜索或粘贴资料链接。'
    if (data.skipped) discoverNotice.value += ' ' + data.skipped + ' 份资料暂不支持读取。'
  } catch (e) {
    if (!valid(signal)) return
    if (e.data?.binding_state) fail(e)
    else discoverNotice.value = '暂时无法获取最近资料，仍可搜索、粘贴链接或查看已读取的资料。'
  } finally { if (valid(signal)) discovering.value = false }
}
function fail(e, resume) {
  if (e.data?.binding_state && e.data.binding_state !== 'ready') {
    reset()
    retry = e.data.binding_state === 'expired' ? resume : null
    deny(e.data)
    return true
  }
  error.value = e.message || '暂时无法读取，请稍后重试'
  authUrl.value = e.data?.authorization_url || ''
  return false
}
function schedule() {
  clearTimeout(timer)
  if (valid(transfer?.signal) && previews.value.some(reading)) timer = setTimeout(poll, 1800)
}
function replace(list) {
  previews.value = list
  picked.value = picked.value.filter(id => available.value.some(row => row.id === id))
}
async function refresh() {
  const signal = transfer?.signal
  if (!valid(signal) || polling.value || locked.value) return
  polling.value = true
  error.value = ''
  try {
    const items = await api.get(endpoint + '/sources', null, { silent: true, signal })
    if (valid(signal)) replace(items)
  } catch (e) { if (valid(signal)) fail(e) }
  finally { if (valid(signal)) { polling.value = false; await flush(); schedule() } }
}
async function poll() {
  const signal = transfer?.signal
  if (!valid(signal)) return
  if (polling.value || locked.value) return schedule()
  polling.value = true
  try {
    for (const item of previews.value.filter(reading)) {
      if (!valid(signal)) break
      const result = await api.get(endpoint + '/sources/' + encodeURIComponent(item.id), null, { silent: true, signal })
      if (!valid(signal)) return
      if (result.binding_state && result.binding_state !== 'ready') {
        return fail({ data: result }, () => restart([item]))
      }
      Object.assign(item, result)
    }
  } catch (e) {
    if (valid(signal)) fail(e, () => restart([...(link.value.trim() ? [] : previews.value.filter(reading))]))
  } finally { if (valid(signal)) { polling.value = false; await flush(); schedule() } }
}
async function search(more) {
  const signal = transfer?.signal
  if (locked.value || !valid(signal) || !keywords.value.trim()) return
  if (mode.value === 'recent') mode.value = 'search'
  busy.value = true
  searchNotice.value = error.value = ''
  try {
    const data = await api.post(endpoint + '/search', { kind: searchKind.value, keywords: keywords.value.trim(),
      space: searchKind.value === 'disk' ? space.value : '', cursor: more ? nextCursor.value : '' }, { silent: true, signal })
    if (!valid(signal)) return
    results.value = more ? [...results.value, ...data.items] : data.items
    if (!more) chosen.value = []
    nextCursor.value = data.has_more ? data.next_cursor : ''
    if (!data.items.length) searchNotice.value = more ? '没有更多结果' : '没有找到相关资料，请换个关键词或粘贴链接。'
    if (data.skipped) searchNotice.value += '有 ' + data.skipped + ' 份资料暂不支持读取。'
  } catch (e) { if (valid(signal)) fail(e, () => search(false)) }
  finally { if (valid(signal)) busy.value = false }
}
function readLinks() {
  const links = [...new Set(link.value.split(/\s+/).filter(Boolean))]
  return read(links.map(url => ({ url })))
}
function restart(items) {
  const urls = items.map(item => verifiedLink(item.url, true)).filter(Boolean)
  if (urls.length && urls.length === items.length) return read(urls.map(url => ({ url })))
  if (mode.value === 'search' && keywords.value.trim()) return search(false)
  if (link.value.trim()) return readLinks()
  error.value = '授权已更新，请重新选择资料。'
}
async function read(items, tableId = '', auto = false) {
  const signal = transfer?.signal
  if (locked.value || !valid(signal) || !items.length) return
  if (items.length > 20) { error.value = '一次最多读取 20 份资料。'; return }
  busy.value = true
  error.value = ''
  let failures = 0
  for (const item of items) {
    if (!valid(signal)) return
    try {
      const body = item.id ? { source_id: item.id, table_id: tableId } : { url: item.url }
      const next = await api.post(endpoint + '/preview', body, { silent: true, signal })
      if (!valid(signal)) return
      chosen.value = chosen.value.filter(id => id !== item.id)
      automatic.value.delete(item.id)
      if (auto) automatic.value.add(next.id)
      replace([next, ...previews.value.filter(row => row.id !== item.id && row.id !== next.id)])
    } catch (e) {
      failures++
      if (!valid(signal) || fail(e, () => restart(items))) return
    }
  }
  if (failures) error.value = failures + ' 份读取失败。' + error.value
  else chosen.value = []
  busy.value = false
  await flush()
  schedule()
}
async function submit() {
  if (!smart.value) return save(selection.value)
  if (locked.value || !selectedCount.value || selectedCount.value > props.limit) return
  for (const item of selection.value) automatic.value.add(item.id)
  if (chosenItems.value.length) await read(chosenItems.value, '', true)
  else await flush()
}
async function flush() {
  if (!smart.value || !automatic.value.size || locked.value) return
  for (const row of previews.value) if (row.state === 'failed') automatic.value.delete(row.id)
  const pending = available.value.filter(row => automatic.value.has(row.id))
  if (pending.length) await save(pending)
}
async function save(items) {
  const signal = transfer?.signal
  if (!valid(signal) || locked.value || !items.length || items.length > props.limit || items.some(row => row.state !== 'ready')) return
  saving.value = true
  error.value = ''
  try {
    if (props.destination === 'imports' || smart.value) {
      for (const item of items) {
        if (!valid(signal)) return
        const body = { source_id: item.id, purpose: props.purpose, intelligent: props.intelligent }
        if (smart.value || smartUpload.value) {
          if (smart.value && !automatic.value.delete(item.id)) continue
          body.intelligent = body.auto_import = true
        }
        const result = await api.post(endpoint + '/confirm', body, { silent: true, signal })
        if (!valid(signal)) return
        item.state = 'imported'
        item.notice = result.sensitive ? result.next_step || result.note : smart.value ? '已提交，请在顶部查看处理进度。' : result.reused ? '已复用本人保存的快照。' : ''
        picked.value = picked.value.filter(id => id !== item.id)
        emit('imported', result)
      }
      if (smart.value) {
        if (!automatic.value.size && !error.value) visible.value = false
      } else if (smartUpload.value) {
        ElMessage.success('已提交 ' + items.length + ' 份资料，请查看处理结果。')
        visible.value = false
      } else ElMessage.success('已保存 ' + items.length + ' 份快照，请在「我的导入」核对处理结果。')
      return
    }
    const body = { destination: props.destination, source_ids: items.map(item => item.id) }
    if (props.destination === 'assistant' && props.context) body.session_id = props.context
    const result = await api.post(endpoint + '/attach', body, { silent: true, signal, timeout: 120000 })
    if (!valid(signal)) return
    if (props.destination === 'assistant') emit('attached', result.files)
    else emit('roster', result)
    visible.value = false
  } catch (e) {
    automatic.value.clear()
    if (valid(signal)) fail(e, () => restart(items.filter(item => item.state === 'ready')))
  } finally { if (valid(signal)) saving.value = false }
}
watch(visible, value => emit('visible', value), { flush:'sync' })
watch(mode, () => { chosen.value = [] }, { flush:'sync' })
watch([searchKind, keywords, space], () => { results.value = []; chosen.value = []; nextCursor.value = searchNotice.value = '' })
watch(() => [props.context, props.disabled], ([, disabled], [old]) => {
  if (visible.value && (disabled || props.context !== old)) visible.value = false
})
defineExpose({ close: () => { visible.value = false } })
onMounted(() => window.addEventListener('focus', checkNow))
onBeforeUnmount(() => window.removeEventListener('focus', checkNow))
</script>

<style scoped>
.wecom-entry, .title, .controls, .search-controls, .connected, .preview-title, .meta, .wecom-button {
  display: flex; align-items: center; gap: 9px; min-width: 0;
}
.wecom-entry { justify-content: space-between; gap: 12px; padding: 16px; margin: 16px 0; border: 1px solid var(--jc-line); border-radius: 10px; background: #fff; }
.wecom-entry p, .tip, .meta, .selection { color: #647287; font-size: 12px; line-height: 1.7; }
.wecom-entry p { margin: 4px 0 0; }
.wecom-button { gap: 5px; flex: none; font: inherit; font-size: 12px; color: var(--jc-brand); height: 30px; padding: 0 8px; border: 0; border-radius: 7px; background: transparent; cursor: pointer; }
.wecom-button:hover { background: #edf3fe; }
.wecom-button .el-icon { font-size: 15px; }
.wecom-button:disabled { opacity: .5; cursor: not-allowed; }
:global(.wecom-picker.el-dialog) { display: flex; flex-direction: column; max-height: 92dvh; max-width: calc(100vw - 20px); border-radius: 16px; overflow: hidden; box-shadow: 0 25px 75px #16294a22; }
:global(.wecom-picker .el-dialog__body) { overflow: auto; overflow-wrap: anywhere; overscroll-behavior: contain; }
:global(.wecom-picker .el-dialog__footer) { padding-top: 13px; border-top: 1px solid #e6ebf2; }
.authorization { display: grid; justify-items: center; text-align: center; gap: 10px; padding: 16px 8px 24px; line-height: 1.65; }
.authorization > .el-icon { font-size: 32px; color: #30509d; }
.authorization strong { color: #23334c; font-size: 16px; }
.authorization p { margin: 0; }
.code { padding: 12px; border-radius: 12px; border: 1px solid #dde3ed; }
.code img { display: block; width: min(204px, 54vw); aspect-ratio: 1; object-fit: contain; }
.mobile { color: #637187; font-size: 12px; }
.source-picker { padding-bottom: 14px; font-size: 13px; line-height: 1.6; color: #334057; }
.connected { flex-wrap: wrap; background: #f1f7f5; color: #246454; border-radius: 9px; padding: 9px 12px; gap: 6px; }
.connected .el-button { margin-left:auto; }
.connected i { width: 7px; height: 7px; border-radius: 50%; background: #2f9269; }
.tip { margin: 8px 0; }
.search-controls { margin: 10px 0; }
.source-type { max-width: 165px; }
.controls { flex-wrap: wrap; justify-content: flex-end; gap: 8px; }
.controls .el-button { margin-left: 0; }
.auto-tip { flex:1 1 100%; font-size:12px; text-align:left; color:#855618; margin:0; line-height:1.55; }
.selection { margin-right: auto; }
.preview-title { margin-top: 22px; color: #26364c; }
.preview-title span { color: #748094; font-size: 12px; }
.preview-title .el-button { margin-left: auto; }
.preview { margin-top: 10px; padding: 14px; border: 1px solid #dfe5ed; border-radius: 10px; background: #fff; }
.preview:has(input:checked) { border-color: #99b6eb; background: #f9fbff; }
.title { flex-wrap: wrap; gap: 6px; }
.title b { flex: 1 1 140px; color: #223148; font-size: 14px; }
.meta { flex-wrap: wrap; margin-top: 5px; }
.text-preview { max-height: 164px; overflow: auto; white-space: pre-wrap; line-height: 1.8; padding: 10px; background: #f3f6fa; border-radius: 8px; }
.warning { color: #976116; }
.error-box { color: #a03829; }
.preview .el-table { margin-bottom: 12px; }
.matches { table-layout: fixed; width: 100%; border-spacing: 0; border-collapse: collapse; margin: 12px 0; }
.matches th, .matches td { padding: 9px 5px; text-align: left; border-bottom: 1px solid #edf0f5; }
.matches th:nth-child(2) { width: 19%; }
.matches th:last-child { width: 80px; }
.matches label { display: flex; align-items: center; gap: 7px; cursor: pointer; }
input[type="checkbox"] { flex: none; accent-color: var(--jc-brand); cursor: pointer; width: 16px; height: 16px; margin: 0; }
@media (max-width: 590px) {
  .wecom-entry, .search-controls { flex-wrap: wrap; }
  .source-type { max-width: none; }
  .search-controls .el-button { width: 100%; min-height: 36px; }
  .selection { flex: 1 1 100%; text-align: left; }
  .controls .el-button { padding: 8px 10px; min-height: 36px; }
  .preview { padding: 11px; }
  .matches th:nth-child(2) { width: 23%; }
  .matches th:last-child { width: 68px; }
}
</style>
