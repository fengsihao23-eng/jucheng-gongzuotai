<template>
  <div class="decision">
    <div v-if="!action">
      <div class="between">
        <h4>选择可提供的资料</h4>
        <small>已选 {{ selected.length }} / 10</small>
      </div>
      <form class="search" @submit.prevent="search">
        <input type="search" v-model.trim="keyword" aria-label="搜索可授权文档" maxlength="100" placeholder="按标题、摘要或正文搜本部门普通资料" />
        <button type="submit" :disabled="disabled || loading">搜索</button>
      </form>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="loading" role="status">正在核对可授权文档…</p>
      <div v-else-if="!options.length" class="empty" role="status">
        <b>{{ query ? '没有匹配的可授权资料，请换个关键词。' : '本部门暂无可授权的普通资料。' }}</b>
        <p>这里只显示本部门已发布、可跨部门授权的正文。仅存原件、含敏感信息或待审核的文档不会列出。</p>
        <button v-if="query" type="button" class="clear" :disabled="disabled" @click="keyword = ''; search()">查看全部可授权资料</button>
      </div>
      <div v-else class="docs">
        <label v-for="doc in options" :key="doc.id">
          <input type="checkbox" :checked="picked(doc)" :disabled="disabled || (selected.length >= 10 && !picked(doc))" @change="toggle(doc)" />
          <span>{{ doc.title }} <small>{{ doc.category }} · {{ doc.version }}</small></span>
        </label>
      </div>
      <div v-if="selected.length" class="tags">
        <button v-for="doc in selected" :key="doc.id" type="button" :disabled="disabled" :aria-label="'移除 ' + doc.title" @click="toggle(doc)">
          {{ doc.title }} ×
        </button>
      </div>
      <label class="duration">有效期 <input type="number" min="1" max="30" step="1" v-model.number="days" aria-label="授权天数" :disabled="disabled" /> 天 <small>1 至 30 天</small></label>
      <label v-if="request.assistant" class="option">
        <input type="checkbox" v-model="assistant" :disabled="disabled" />
        允许对方在小聚中查阅
      </label>
      <small>只提供选中文档的当前版本正文。更新或下架后，原授权失效。</small>
    </div>
    <div v-else class="confirm">
      <h4>{{ approving ? '核对授权范围' : '确认拒绝申请？' }}</h4>
      <template v-if="approving">
        <p>{{ request.requester_name }} · {{ assistant ? '本人及小聚只读' : '仅本人阅读' }} · {{ days }} 天</p>
        <ul><li v-for="doc in selected" :key="doc.id">{{ doc.title }} · {{ doc.version }}</li></ul>
      </template>
      <p v-else>不会开放任何资料。</p>
    </div>
    <label class="note">给同事的回复 <small>选填</small>
      <textarea maxlength="300" rows="2" aria-label="给同事的回复" v-model.trim="note" placeholder="补充使用说明或说明原因" :disabled="disabled" />
    </label>
    <div class="actions">
      <template v-if="action">
        <el-button :disabled="disabled" @click="action=''">返回修改</el-button>
        <el-button :type="approving ? 'primary' : 'danger'" :loading="disabled" @click="submit">
          {{ approving ? '确认授权' : '确认拒绝' }}
        </el-button>
      </template>
      <template v-else>
        <el-button :disabled="disabled" @click="action = 'reject'">拒绝</el-button>
        <el-button type="primary" :disabled="disabled || !canApprove" @click="action = 'approve'">核对授权</el-button>
      </template>
    </div>
  </div>
</template>
<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import api, { sessionChanged } from '@/api/client'

const props = defineProps({ request:Object, disabled:Boolean })
const emit = defineEmits(['decide','denied'])
const options = ref([]), selected = ref([]), keyword = ref(''), query = ref(''), note = ref('')
const loading = ref(false), error = ref(''), action = ref('')
const days = ref(7), assistant = ref(false)
const canApprove = computed(() => !loading.value && selected.value.length && Number.isInteger(days.value) && days.value >= 1 && days.value <= 30)
const approving = computed(() => action.value === 'approve')
const picked = doc => selected.value.some(it => it.id === doc.id)
function toggle(doc) {
  if (picked(doc)) selected.value = selected.value.filter(it => it.id !== doc.id)
  else if (selected.value.length < 10) selected.value.push(doc)
}
let controller
async function search() {
  controller?.abort()
  controller = new AbortController()
  const signal = controller.signal
  query.value = keyword.value
  loading.value = true
  error.value = ''
  options.value = []
  try {
    const data = await api.get('/kb/sharing/' + props.request.id + '/choices', { q: query.value }, { signal, silent:true })
    if (signal.aborted || sessionChanged()) return
    options.value = data.items
    selected.value = selected.value.filter(doc => !options.value.some(it => it.id === doc.id && it.revision !== doc.revision))
  } catch (e) {
    if (signal.aborted || sessionChanged()) return
    if ([40301,40401,40901].includes(e.code)) return emit('denied')
    error.value = e.message || '未获取文档，请重新搜索。'
  } finally {
    if (!signal.aborted) loading.value = false
  }
}
function submit() {
  if (props.disabled || !action.value || sessionChanged()) return
  const choice = {action:action.value, note:note.value}
  if (approving.value) {
    if (!canApprove.value) return
    choice.documents = selected.value.map(({id,revision}) => ({id,revision}))
    choice.days = days.value
    choice.assistant = props.request.assistant && assistant.value
  }
  emit('decide',choice)
}
onMounted(search)
onBeforeUnmount(() => controller?.abort())
</script>
<style scoped>
.between,.actions,.search,.docs label,.duration,.option,.tags { display:flex; align-items:center; gap:9px; }
.between { justify-content:space-between; }
h4,p { margin:0; }
h4 { font-size:15px; }
small,.empty { color:#69778b; font-size:12px; }
.search { margin:10px 0; }
input:not([type=checkbox]),textarea { min-width:0; box-sizing:border-box; border:1px solid #d6dce6; border-radius:8px; padding:8px 10px; font:inherit; color:inherit; }
input[type=search] { flex:1; }
input[type=checkbox] { width:16px; height:16px; margin:3px 0 0; flex:none; accent-color:var(--jc-brand); }
input[type=number] { width:70px; padding:5px 9px; }
.search button,.tags button { font:inherit; color:var(--jc-brand); background:var(--jc-brand-50); border:0; border-radius:8px; cursor:pointer; padding:9px 12px; }
.tags { flex-wrap:wrap; padding-top:10px; }
.tags button { font-size:12px; max-width:100%; overflow-wrap:anywhere; padding:4px 9px; }
.docs { overflow:auto; max-height:min(32dvh,245px); border:1px solid #e3e7ef; border-radius:10px; }
.docs label { align-items:flex-start; cursor:pointer; padding:9px 12px; }
.docs label:hover,.confirm { background:#f4f7fe; }
.docs small { display:block; }
.empty { padding:12px; background:#f6f8fb; border-radius:9px; }
.duration { margin:14px 0; flex-wrap:wrap; }
.option { cursor:pointer; margin:10px 0 3px; }
.note { display:block; margin:14px 0 8px; }
textarea { display:block; width:100%; margin-top:7px; resize:vertical; }
.actions { justify-content:flex-end; flex-wrap:wrap; }
.actions .el-button { min-height:36px; margin:0; }
.confirm { padding:15px; border-radius:12px; }
.confirm p { margin:6px 0; }
.confirm ul { margin:6px 0 0; padding-left:17px; }
.empty b { color:#3c4b67; font-size:13px; }
.empty p { margin-top:5px; }
.clear { background:none; border:0; padding:6px 0 0; color:var(--jc-brand); cursor:pointer; font:inherit; }
p[role=alert] { color:#9b451c; }
</style>
