<template>
  <section v-if="data && (data.projects.length || data.todos.length)" class="my-work" aria-label="我的工作入口">
    <div class="heading">
      <div><h2>{{ data.can_manage ? '项目与当前工作' : '我的项目与工作' }}</h2><p>从这里接任务、回复要求、查看进展。</p></div>
      <router-link v-if="mobile" to="/operations" class="all-projects">全部项目 <el-icon><ArrowRight /></el-icon></router-link>
      <el-button v-else @click="load">刷新工作</el-button>
    </div>
    <div class="work-counts" role="group" aria-label="筛选我的待办">
      <button :aria-pressed="filter === 'all'" @click="filter = 'all'">我的待办 <b>{{ data.stats.todos }}</b></button>
      <button :aria-pressed="filter === 'needs_update'" @click="filter = 'needs_update'">待反馈 <b>{{ data.stats.needs_feedback }}</b></button>
      <button :aria-pressed="filter === 'pending_replies'" @click="filter = 'pending_replies'">待回复 <b>{{ data.stats.replies }}</b></button>
      <button :aria-pressed="filter === 'review'" @click="filter = 'review'">待审核 <b>{{ data.stats.reviews }}</b></button>
    </div>
    <div v-if="data.projects.length" class="project-links">
      <h3>项目进展</h3>
      <router-link v-for="p in projects" :key="p.id" :to="`/operations/${p.id}`">
        <b>{{ p.name }}</b>
        <span><span :class="{ pending: p.mine_pending }">{{ p.mine_pending }} 项待我处理</span> · {{ p.stats.done }}/{{ p.stats.total }} 已完成</span>
      </router-link>
      <el-button v-if="mobile && data.projects.length > previewSize" link type="primary" :aria-expanded="expanded"
                 @click="expanded = !expanded">
        {{ expanded ? '收起' : `展开其余 ${data.projects.length - previewSize} 个项目` }}
      </el-button>
    </div>
    <ul v-if="todos.length" class="work-list">
      <li v-for="t in todos.slice(0, 8)" :key="t.id">
        <button @click="openTask(t)">
          <span><b>{{ t.title }}</b><small>{{ t.project_name }} · <span>截止 {{ t.due_date }}</span></small></span>
          <StatusPill :text="t.pending_replies ? '待我回复' : t.can_review || t.can_review_delay ? '待我审核' : t.overdue ? '已逾期' : t.needs_update ? '待反馈' : '进行中'" :tone="t.overdue ? 'warn' : 'brand'" />
        </button>
      </li>
    </ul>
    <p v-else class="jc-muted jc-small">当前筛选下没有待办，可进入项目查看已完成事项。</p>
    <el-button v-if="data.todos.length > 8" link type="primary" @click="router.push('/operations?view=todos&mine=1')">查看全部待办</el-button>
    <details v-if="data.recent.length"><summary>最近进展</summary><ul class="work-list"><li v-for="t in data.recent" :key="t.id"><button @click="openTask(t)"><span><b>{{ t.project_name }} · {{ t.title }}</b><small>{{ t.owner_name }} · {{ datetime(t.last_feedback_at) }}</small><p>{{ t.latest_feedback }}</p></span></button></li></ul></details>
  </section>
</template>
<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ArrowRight } from '@element-plus/icons-vue'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import api from '@/api/client'
import { datetime } from '@/utils/format'
const props = defineProps({ mobile: Boolean })
const router = useRouter(), data = ref(null), filter = ref('all')
const previewSize = 4
const expanded = ref(false)
const projects = computed(() => {
  const all = data.value?.projects || []
  return props.mobile && !expanded.value ? all.slice(0, previewSize) : all
})
let revision = 0
async function load() { const current = ++revision; try { const result = await api.get('/portal/work', null, { silent: true }); if (current === revision) data.value = result } catch { if (current === revision) data.value = null } }
const todos = computed(() => (data.value?.todos || []).filter(t => filter.value === 'all' || (filter.value === 'review' ? t.can_review || t.can_review_delay : filter.value === 'needs_update' ? t.needs_update && t.can_feedback : t[filter.value])))
function openTask(t) { router.push(`/operations/${t.project_id}?task=${t.id}`) }
onMounted(load); useBusinessRefresh(load, { interval: AUTO_REFRESH_MS })
defineExpose({ refresh: load })
</script>
<style scoped>
.my-work { background: var(--jc-surface); border: 1px solid var(--jc-line); border-radius: 9px; padding: 20px; margin-bottom: 24px; }
.heading { display: flex; gap: 12px; justify-content: space-between; align-items: center; }
.heading h2 { font-size: 20px; margin: 0; }
.heading p { color: var(--jc-ink-3); font-size: 13px; }
.work-counts { display: grid; grid-template-columns: repeat(4,minmax(0,1fr)); gap: 10px; }
.work-counts button { padding: 12px; border: 1px solid var(--jc-line); background: var(--jc-bg); border-radius: 6px; text-align: left; color: var(--jc-ink-2); cursor: pointer; }
.work-counts b { display: block; font-size: 23px; color: var(--jc-brand); margin-top: 6px; }
.project-links { display: flex; flex-wrap: wrap; gap: 10px; margin: 17px 0; }
.project-links a { display: flex; flex-direction: column; gap: 6px; border: 1px solid var(--jc-line); padding: 12px 15px; border-radius: 6px; color: var(--jc-brand); text-decoration: none; }
.project-links span { font-size: 12px; color: var(--jc-ink-3); }
.work-list { padding: 0; list-style: none; }
.work-list button { width: 100%; display: flex; justify-content: space-between; align-items: center; gap: 15px; text-align: left; background: none; border: 0; border-top: 1px solid var(--jc-line); padding: 12px 0; color: var(--jc-ink); cursor: pointer; font: inherit; }
.work-list small { display: block; color: var(--jc-ink-3); margin-top: 5px; }
.work-list p { font-size: 13px; margin: 6px 0 0; white-space: pre-wrap; }
summary { cursor: pointer; color: var(--jc-ink-2); }
.project-links h3 { display: none; }

@media (max-width: 760px) {
  /* 让筛选结果紧跟筛选按钮，项目较多时也能立即看到待办。 */
  .my-work {
    display: flex; flex-direction: column; reading-flow: flex-visual;
    padding: 14px; margin-bottom: 12px;
  }
  .heading { margin: -6px 0 8px; }
  .heading h2 { font-size: 17px; }
  .heading p { display: none; }
  .heading .el-button {
    min-height: 44px; padding-inline: 8px; margin-right: -8px;
    border: 0; font-size: 13px; color: var(--jc-brand);
  }
  .all-projects {
    min-height: 44px; display: inline-flex; align-items: center; gap: 3px;
    flex-shrink: 0; font-size: 13px; font-weight: 500; text-decoration: none;
  }
  .project-links .el-button { width: 100%; min-height: 44px; }

  .work-counts { gap: 6px; }
  .work-counts button {
    padding: 9px 2px; text-align: center; font-size: 13px; line-height: 1.4;
    background: var(--jc-surface-2); border-color: var(--jc-line-2); overflow-wrap: anywhere;
  }
  .work-counts b { font-size: 21px; line-height: 1.2; margin-top: 4px; }
  .work-counts button[aria-pressed="true"] {
    background: var(--jc-brand-50); color: var(--jc-brand); border-color: var(--el-color-primary-light-7);
    font-weight: 600;
  }
  .work-list { margin: 4px 0 0; }
  .work-list button {
    display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 3px 8px;
    border-color: var(--jc-line-2); line-height: 1.45; overflow-wrap: anywhere;
  }
  .work-list li:first-child button { border-top: none; }
  .work-list button > span:first-child { display: contents; }
  .work-list .jc-pill { grid-column: 2; grid-row: 1; }
  .work-list small, .work-list p { grid-column: 1 / -1; margin: 0; }
  .work-list small > span { display: inline-block; }
  .work-list small, .project-links span {
    font-size: 12.5px; color: color-mix(in srgb, var(--jc-ink-3) 70%, var(--jc-ink-2));
  }
  .my-work > .el-button { align-self: center; min-height: 44px; }

  .project-links { order: 1; display: block; margin: 0; }
  .project-links h3 {
    display: block; border-top: 1px solid var(--jc-line); margin: 2px 0 0;
    font-size: 15px; padding: 14px 0 2px;
  }
  .project-links a {
    position: relative; padding: 11px 22px 11px 0; gap: 3px; line-height: 1.45;
    border: 0; border-radius: 0; overflow-wrap: anywhere;
  }
  .project-links a + a { border-top: 1px solid var(--jc-line-2); }
  .project-links a::after {
    content: ''; position: absolute; top: 50%; right: 5px; width: 7px; height: 7px;
    border: solid var(--jc-ink-4); border-width: 1.5px 1.5px 0 0; transform: translateY(-50%) rotate(45deg);
  }
  .project-links .pending { color: var(--jc-brand); font-weight: 500; }
  .project-links a:active, .work-list button:active { background: var(--jc-brand-50); }
  details { order: 2; border-top: 1px solid var(--jc-line); }
  summary { min-height: 44px; line-height: 44px; }
}
</style>
