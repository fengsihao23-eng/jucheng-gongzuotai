<template>
  <section class="jc-card order-team" aria-labelledby="order-team-title">
    <header class="team-header">
      <h2 id="order-team-title">售后工程师工作量</h2>
      <div class="team-summary">
        <span><b>{{ summary.headcount }}</b> 位在职</span>
        <span>本月派单 <b>{{ summary.order_count }}</b> 张</span>
        <span>人均派单 <b>{{ average }}</b> 张</span>
      </div>
    </header>

    <div v-if="people.length" class="team-columns" aria-hidden="true">
      <span>工程师</span><span>当月实际完成</span><span>本月提交</span><span>按时接单</span><span>按时完成</span><span>绩效得分</span>
    </div>
    <ul v-if="people.length" class="team-list">
      <li v-for="person in people" :key="person.owner_id" class="team-row">
        <div class="team-person">
          <span class="team-avatar" aria-hidden="true">{{ person.owner_name.slice(0, 1) }}</span>
          <span class="person-name">{{ person.owner_name }}</span>
        </div>
        <div class="team-load">
          <div class="load-caption">
            <small class="mobile-label">当月实际完成</small>
            <button v-if="person.completed_count" type="button" class="team-link jc-num"
                    :aria-label="`查看${person.owner_name}当月实际完成 ${person.completed_count} 张`"
                    @click="emit('inspect', { ownerId: person.owner_id, basis: 'completed' })">{{ person.completed_count }}</button>
            <b v-else class="jc-num">0</b>
            <small v-if="person.average_rate != null" class="load-ratio">达部门人均 {{ formatWorkOrderRate(person.average_rate) }}</small>
          </div>
          <div class="load-track" aria-hidden="true"><i :style="{ width: `${person.completed_count / maxCompleted * 100}%` }" /></div>
        </div>
        <div class="team-measure">
          <small class="mobile-label">本月提交</small>
          <button v-if="person.order_count" type="button" class="team-link jc-num"
                  :aria-label="`查看${person.owner_name}本月提交 ${person.order_count} 张`"
                  @click="emit('inspect', { ownerId: person.owner_id, basis: 'submitted' })">{{ person.order_count }}</button>
          <b v-else class="jc-num">0</b>
        </div>
        <div class="team-measure">
          <small class="mobile-label">按时接单</small>
          <b class="jc-num">{{ formatWorkOrderRate(person.response_rate) }}</b>
          <small v-if="person.order_count" class="measure-note">{{ person.timely_response_count }} / {{ person.order_count }} 张</small>
        </div>
        <div class="team-measure">
          <small class="mobile-label">按时完成</small>
          <b class="jc-num">{{ formatWorkOrderRate(person.completion_rate) }}</b>
          <small v-if="person.due_count" class="measure-note">{{ person.timely_completion_count }} / {{ person.due_count }} 张</small>
        </div>
        <div class="team-measure">
          <small class="mobile-label">绩效得分</small>
          <el-popover v-if="person.performance" title="绩效得分明细" trigger="click" placement="bottom-end" :width="286">
            <template #reference>
              <button type="button" class="team-score jc-num" :aria-label="`${person.owner_name}绩效得分 ${person.performance.total} 分，查看计算明细`">
                {{ person.performance.total }}
              </button>
            </template>
            <dl class="score-breakdown">
              <div v-for="item in person.performance.breakdown" :key="item.key">
                <dt>{{ item.label }} <small>{{ item.rate }} × {{ item.weight }} 分</small></dt>
                <dd>{{ item.points }} 分</dd>
              </div>
              <div class="score-total"><dt>合计</dt><dd>{{ person.performance.total }} 分</dd></div>
            </dl>
            <p class="score-rule">处理量按最高 150% 计。单项得分截取两位小数后相加。</p>
          </el-popover>
          <span v-else class="jc-muted" title="有指标缺少统计数据，暂无法计算">—</span>
        </div>
      </li>
    </ul>
    <p v-else class="team-empty">通讯录暂无在职售后工程师</p>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import { formatWorkOrderRate, workOrderPerformance } from '@/views/technicalOrderPerformance'

const props = defineProps({ summary: { type: Object, required: true } })
const emit = defineEmits(['inspect'])
const formatter = new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 })
const average = computed(() => props.summary.average == null ? '—' : formatter.format(props.summary.average))
const people = computed(() => props.summary.people.map(person => ({ ...person, performance: workOrderPerformance(person) }))
  .sort((a, b) => b.completed_count - a.completed_count || b.order_count - a.order_count))
const maxCompleted = computed(() => Math.max(1, ...people.value.map(person => person.completed_count)))
</script>

<style scoped>
.order-team { min-width: 0; }
.team-header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 8px 16px; padding: 16px 18px 14px; }
.team-header h2 { margin: 0; font-size: 16px; font-weight: 650; }
.team-summary { display: flex; flex-wrap: wrap; gap: 6px 16px; font-size: 12px; color: var(--jc-ink-3); }
.team-summary b { color: var(--jc-ink); }
.team-columns, .team-row { display: grid; grid-template-columns: minmax(110px, 1fr) minmax(164px, 1.65fr) minmax(80px, .65fr) repeat(2, minmax(86px, .8fr)) minmax(68px, .64fr); align-items: center; column-gap: 14px; padding-inline: 18px; }
.team-columns { background: #f8f9fc; color: var(--jc-ink-3); padding-block: 9px; font-size: 12px; }
.team-list { list-style: none; margin: 0; padding: 0; }
.team-row { min-height: 66px; padding-block: 11px; color: var(--jc-ink); }
.team-row + .team-row { border-top: 1px solid var(--jc-line-2); }
.team-person { display: flex; align-items: center; gap: 9px; min-width: 0; font-weight: 600; }
.team-avatar { display: grid; place-items: center; width: 32px; height: 32px; flex: 0 0 32px; border-radius: 50%; background: var(--jc-brand-50); color: var(--jc-brand); }
.person-name { overflow-wrap: anywhere; }
.team-load, .team-measure { min-width: 0; }
.team-measure { display: grid; justify-items: start; }
.team-measure b, .load-caption b { font-weight: 600; }
.measure-note, .load-ratio, .mobile-label { font-size: 11px; color: var(--jc-ink-3); }
.measure-note { margin-top: 2px; }
.load-caption { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 8px; }
.load-track { margin-top: 6px; height: 6px; background: #eaf1ef; border-radius: 3px; overflow: hidden; }
.load-track i { display: block; height: 100%; border-radius: inherit; background: #518d7b; }
.team-link, .team-score { cursor: pointer; font: inherit; font-weight: 650; color: var(--jc-brand); border: 0; border-radius: 5px; }
.team-link { background: none; padding: 1px 0; }
.team-link:hover { text-decoration: underline; text-underline-offset: 3px; }
.team-score { padding: 4px 8px; background: var(--jc-brand-50); }
.team-score:hover { background: var(--jc-brand-100); }
.mobile-label { display: none; }
.score-breakdown { margin: 0; }
.score-breakdown > div { display: flex; justify-content: space-between; gap: 8px; padding: 5px 0; }
.score-breakdown small { display: block; color: var(--jc-ink-3); }
.score-breakdown dd { margin: 0; white-space: nowrap; font-variant-numeric: tabular-nums; }
.score-total { border-top: 1px solid var(--jc-line); font-weight: 600; }
.score-rule, .team-empty { color: var(--jc-ink-3); font-size: 12px; }
.score-rule { margin: 5px 0 0; }
.team-empty { margin: 0; padding: 24px; text-align: center; }
@media (max-width: 900px) {
  .team-columns { display: none; }
  .team-header { padding-bottom: 12px; }
  .team-row { grid-template-columns: repeat(4, minmax(0, 1fr)); row-gap: 10px; column-gap: 8px; padding-block: 12px; }
  .team-person, .team-load { grid-column: span 2; }
  .mobile-label { display: inline; }
}
@media (max-width: 520px) { .team-header, .team-row { padding-inline: 12px; } .team-avatar { width: 28px; height: 28px; flex-basis: 28px; } }
</style>
