<template>
  <article v-if="mine" class="smart-receipt" data-audit-private aria-label="我的导入结果">
    <div>
      <b>{{ mine.filename }}</b>
      <p :class="{ attention: actionable }">{{ importResult(mine) || mine.status_name }}</p>
    </div>
    <el-button v-if="mine.status !== 'processing'" :type="actionable ? 'primary' : 'default'"
      :disabled="disabled" size="small" plain @click="open = true">{{ actionable ? actionLabel(mine) : '查看清单' }}</el-button>
    <span v-else role="status">处理中</span>
    <ImportDecision v-model="open" :batch-id="mine.id" @revised="update" @decided="update" />
  </article>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useAuth } from '@/store/auth'
import api, { sessionChanged } from '@/api/client'
import { announceBusinessChange } from '@/composables/useBusinessRefresh'
import { actionLabel, importResult, isOwner, needsAction, smartPlan } from '@/composables/importPlan'
import ImportDecision from '@/components/ImportDecision.vue'

const props = defineProps({ result: Object, disabled: Boolean })
const auth = useAuth()
const owner = auth.profile?.id, revision = auth.profile?.permission_revision, epoch = auth.sessionEpoch
const open = ref(false), updated = shallowRef(null)
const active = new AbortController()
let timer
function valid(item) {
  return !active.signal.aborted && !sessionChanged() && auth.profile?.id === owner && epoch === auth.sessionEpoch &&
    revision === auth.profile?.permission_revision && auth.hasMenu('imports') && item?.id === props.result.data?.id &&
    isOwner(item, owner) && !item.sensitive && item.channel === 'xiaoju' && smartPlan(item)
}
const mine = computed(() => {
  const value = updated.value || props.result.data
  return valid(value) && !value.hidden ? value : null
})
const actionable = computed(() => needsAction(mine.value, owner))
function update(item) {
  if (!valid(item)) return
  updated.value = item
  if (item.status === 'done') announceBusinessChange()
}
watch(mine, item => {
  clearTimeout(timer)
  if (item?.status !== 'processing') return
  timer = setTimeout(async () => {
    if (!valid(item)) return
    try {
      const latest = await api.get('/imports/' + item.id, {}, { silent: true, signal: active.signal })
      if (valid(latest)) update(latest)
      else updated.value = { hidden: true }
    } catch (e) {
      if (e.staleSession || [40101,40102,40301,40401].includes(e.code)) updated.value = { hidden: true }
      else if (valid(item)) updated.value = { ...item, status: 'unknown', note: '暂时无法刷新，请打开导入记录核对进度。' }
    }
  }, 2500)
}, { immediate: true })
onBeforeUnmount(() => { active.abort(); clearTimeout(timer) })
</script>

<style scoped>
.smart-receipt { display:flex; flex-wrap:wrap; align-items:center; gap:12px; padding:12px 14px; margin-top:10px;
  border:1px solid var(--jc-brand-100); border-radius:12px; color:var(--jc-ink); font-size:13px; line-height:1.5; }
.smart-receipt > div { min-width:0; flex:1 1 220px; overflow-wrap:anywhere; }
p { margin:3px 0 0; font-size:12px; color:var(--jc-ink-2); }
.attention { color:var(--jc-warn); }
</style>
