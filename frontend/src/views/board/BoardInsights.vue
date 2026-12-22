<template>
  <section class="insights" :class="{ dark }" aria-label="经营趋势与构成">
    <article class="insight history" :class="{ lit: active === 2 }">
      <header>
        <h3>月度经营历史</h3>
        <div v-if="metrics.length > 1" class="switch" aria-label="趋势指标">
          <button v-for="m in metrics" :key="m.key" type="button" :aria-pressed="metric === m.key" @click="choice = m.key">{{ m.title }}</button>
        </div>
      </header>
      <div v-if="peak" class="context">
        <span>{{ monthly.year }} 年 · {{ metricTitle }}（{{ unit }}）</span>
        <span>峰值 {{ month(peak.month) }} <b>{{ metric === 'sign_count' ? peak.sign_count + ' 份' : amount(peak[metric]) }}</b></span>
      </div>
      <Chart v-if="peak && samples.length >= 2" :option="chart" :height="dark ? '216px' : '230px'" @click="selectMonth" />
      <div v-else-if="peak" class="single">
        <b>{{ month(peak.month) }} · {{ metric === 'sign_count' ? peak.sign_count + ' 份' : amount(peak[metric]) }}</b>
        <p>只有该月记录了非零{{ metricTitle }}。具体数值可在月度明细中查看。</p>
      </div>
      <div v-else class="single">
        <b>{{ monthly.sign_available === false ? '签约来源待核对' : '暂无可绘制的月度变化' }}</b>
        <p>{{ monthly.note || '请查看月度明细，核对已登记的签约和回款。' }}</p>
      </div>
      <footer>
        <span>{{ monthly.sign_available === false ? '签约额未提供' : '年度签约 ' + amount(signed) }}
          · 回款数据覆盖 {{ receipts.length }} 个月</span>
        <button type="button" class="more" :aria-expanded="showMonths" @click="showMonths = !showMonths">{{ showMonths ? '收起明细' : '月度明细' }}</button>
      </footer>
      <div v-if="showMonths" class="matrix">
        <table>
          <thead><tr><th>月份</th><th>签约额（元）</th><th>份数</th><th>回款额（元）</th><th>笔数</th></tr></thead>
          <tbody><tr v-for="r in rows" :key="r.month" :class="{ current: r.month === period }">
            <td><button type="button" class="more" @click="changeMonth(r.month)">{{ r.month }}</button></td>
            <td>{{ raw(r.sign_amount) }}</td><td>{{ r.sign_count ?? '—' }}</td>
            <td>{{ raw(r.pay_amount) }}</td><td>{{ r.pay_count ?? '—' }}</td>
          </tr></tbody>
        </table>
      </div>
    </article>

    <article class="insight mix" :class="{ lit: active === 2 }">
      <header>
        <h3>签约构成</h3>
        <select v-if="groups.length > 1" aria-label="签约构成维度" :value="group?.field" @change="dimension = $event.target.value">
          <option v-for="g in groups" :key="g.field" :value="g.field">按{{ g.label }}</option>
        </select>
      </header>
      <div v-if="group" class="context">
        <span>截至 {{ overview.date }} · 按{{ group.label }}</span>
        <span>{{ sign.year.missing_amount ? '仅统计已注明金额' : '本年累计' }}</span>
      </div>
      <div v-if="segments.length" class="mix-body">
        <div v-if="canDonut" class="ring" :style="{ background: ring }" role="img"
             :aria-label="group.label + '占比，' + summary">
          <span><strong>{{ percent(focus.share, 1) }}</strong><small>{{ focus.name }}</small></span>
        </div>
        <div class="legend" :class="{ full: !canDonut }" data-audit-private>
          <button v-for="(row, index) in segments" :key="index" type="button" :class="{ focused: index === selected }"
                  @mouseenter="hovered = index" @focus="hovered = index" @click="pickGroup(row, index)">
            <i :style="{ background: row.color }" />
            <span :title="row.name">{{ row.name }}</span>
            <b :title="yuan(row.amount)">{{ amount(row.amount) }}</b>
            <small v-if="canDonut">{{ row.share == null ? '—' : percent(row.share, 1) }}</small>
          </button>
        </div>
      </div>
      <div v-else class="single">
        <b>{{ sign.year.available === false ? '年度签约来源待核对' : amount(sign.year.amount) }}</b>
        <p>{{ sign.year.note || '没有可按业务线、区域或季度分组的签约记录。' }}</p>
      </div>
      <footer>
        <span v-if="focus">{{ focus.name }} · {{ focus.count }} 份{{ focus.missing_amount ? ' · ' + focus.missing_amount + ' 份未注明金额' : '' }}</span>
        <button v-if="canGo(sign.year.drill)" class="more" type="button" @click="go(sign.year.drill)">合同台账</button>
      </footer>
    </article>

    <article class="insight cash" :class="{ lit: active === 0 }">
      <header>
        <h3>回款进展</h3>
        <button type="button" v-if="canGo(pay.drill)" class="more" @click="go(pay.drill)">回款明细</button>
      </header>
      <div class="context"><span>{{ period }} · {{ overview.source ? '按原表已核实到账统计' : '按到账日期统计' }}</span>
        <span v-if="pay.target > 0 && known(pay.rate)">目标达成 <b>{{ percent(pay.rate) }}</b></span>
      </div>
      <div class="cash-metrics">
        <div v-for="item in cashMetrics" :key="item.label">
          <span>{{ item.label }}</span>
          <strong :title="yuan(item.value)" :class="{ absent: !known(item.value) }">{{ known(item.value) ? amount(item.value) : '未提供' }}</strong>
          <small v-if="item.detail">{{ item.detail }}</small>
        </div>
      </div>
      <div class="month-heading"><b>{{ monthly.year }} 年 · 月度到账</b>
        <span>{{ receipts.length ? '覆盖 ' + receipts.length + ' 个月，合计 ' + amount(received) : '暂无已核实月度回款' }}</span>
      </div>
      <div class="months" aria-label="各月回款登记情况" @mouseleave="inspected = ''">
        <button v-for="r in rows" type="button" :key="r.month" :class="{ reported: known(r.pay_amount), inspected: r.month === currentReceipt?.month }"
          :title="r.month + ' · ' + yuan(r.pay_amount)" :aria-label="r.month + ' 实际回款 ' + yuan(r.pay_amount)"
          @mouseenter="inspected = r.month" @focus="inspected = r.month" @click="changeMonth(r.month)">{{ month(r.month) }}</button>
      </div>
      <div v-if="currentReceipt" class="cash-note">
        <span>{{ month(currentReceipt.month) }}到账 <b>{{ yuan(currentReceipt.pay_amount) }}</b>
          {{ currentReceipt.pay_count == null ? '' : ' · ' + currentReceipt.pay_count + ' 笔' }}</span>
        <span v-if="receipts.length < rows.length">灰色月份未提供</span>
      </div>
      <p v-if="pay.note && !known(pay.amount)" class="note">{{ pay.note }}</p>
      <p v-else-if="!daily && known(pay.amount) && pay.amount > 0" class="note">到账明细未提供完整日期，按月展示。</p>
      <p class="note" v-if="pay.target_note || known(pay.planned_amount)">
        {{ [pay.target_note, known(pay.planned_amount) ? '预估回款不计入实际到账' : ''].filter(Boolean).join(' · ') }}
      </p>
    </article>

    <article class="insight prospects" :class="{ lit: active === 3 }">
      <header>
        <h3>{{ overview.source ? '商机状态分布' : '商机漏斗' }}</h3>
        <button v-if="canGo(opp.drill)" class="more" type="button" @click="go(opp.drill)">商机信息</button>
      </header>
      <div class="context">
        <span>本月新增 <b>{{ opp.month.count ?? '—' }}</b> 个 · 本周新增 <b>{{ opp.week.count ?? '—' }}</b> 个</span>
        <span v-if="stageCount">共 {{ stageCount }} 个</span>
      </div>
      <Chart v-if="!overview.source && stages.filter(s => s.stage !== 'lost' && s.count > 0).length > 1"
             :option="funnelOption(opp, dark)" height="190px" @click="p => go(p.data?.drill)" />
      <div v-else-if="stageCount" class="stages" data-audit-private>
        <button v-for="(stage,i) in stages" type="button" :key="stage.stage" :disabled="!canGo(stage.drill)"
                :title="stage.name + (known(stage.amount) ? ' · ' + yuan(stage.amount) : '')" @click="go(stage.drill)">
          <span>{{ stage.name }}</span><span class="track"><i :style="{ width: (stage.count / stageCount * 100) + '%', background: colors[i % colors.length] }"/></span>
          <b>{{ stage.count }}</b><small>{{ percent(stage.count / stageCount, 1) }}</small>
        </button>
      </div>
      <div class="single" v-else><b>暂无商机状态记录</b><p>当前范围没有可统计的状态分组。</p></div>
      <p class="note">{{ opp.note || '在跟进 ' + amount(opp.open_amount) + ' · 本周新增 ' + amount(opp.week.amount) }}</p>
    </article>

    <article v-if="lineBars" class="insight" :class="{ wide: !daily, lit: active === 0 }">
      <header><h3>业务线回款</h3><span>本月实际{{ pay.target > 0 ? '与目标' : '' }}</span></header>
      <Chart :option="lineBarOption(pay, dark)" height="224px" @click="p => go(pay.by_line[p.dataIndex]?.drill)" />
    </article>
    <article v-if="daily" class="insight" :class="{ wide: !lineBars, lit: active === 0 }">
      <header><h3>{{ pay.target > 0 ? '本月每日累计回款 vs 目标线' : '本月每日累计回款' }}</h3><span>截至 {{ overview.date }}</span></header>
      <Chart :option="dailyOption(pay, dark)" height="224px" />
    </article>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import dayjs from 'dayjs'
import { useAuth } from '@/store/auth'
import { percent, yuanAmount as raw } from '@/utils/format'
import { dailyOption, lineBarOption, funnelOption } from '../board-charts'
import { amount, groupOptions, known, month, nonzero, numeric, palette, trend, yuan } from './series'

const props = defineProps({ overview: Object, monthly: Object, dark: Boolean, active: Number })
const emit = defineEmits(['period'])
const auth = useAuth(), router = useRouter()
const period = computed(() => props.overview.period || props.overview.payment.period)
const pay = computed(() => props.overview.payment)
const sign = computed(() => props.overview.sign)
const opp = computed(() => props.overview.opportunity)
const rows = computed(() => (props.monthly.months || []).filter(row => row.month <= dayjs().format('YYYY-MM')))
const receipts = computed(() => rows.value.filter(r => known(r.pay_amount)))
function subtotal(field) {
  const entries = rows.value.filter(row => known(row[field]))
  return entries.length ? entries.reduce((s, row) => s + Math.round(Number(row[field]) * 100), 0) / 100 : null
}
const signed = computed(() => subtotal('sign_amount'))
const received = computed(() => subtotal('pay_amount'))
const stages = computed(() => (opp.value.funnel || []).filter(row => known(row.count) && Number(row.count) >= 0 &&
  (props.overview.source || row.stage !== 'lost')))
const stageCount = computed(() => stages.value.reduce((n, row) => n + Number(row.count), 0))
const choice = ref(''), dimension = ref(''), inspected = ref(''), hovered = ref(0), showMonths = ref(false)
const colors = computed(() => palette(props.dark))
function canGo(target) {
  return !!target?.path && auth.hasMenu(({ '/collections': 'collections', '/contracts': 'contracts', '/opportunities': 'opportunities' })[target.path])
}
function go(target) { if (canGo(target)) router.push({ path: target.path, query: target.query || {} }) }
function changeMonth(value) {
  if (props.dark) router.push({ path: '/board', query: { period: value } })
  else emit('period', value)
}
function selectMonth(point) {
  const row = rows.value[point.dataIndex]
  if (row) changeMonth(row.month)
}
watch(period, () => { inspected.value = ''; hovered.value = 0 })
watch(dimension, () => { hovered.value = 0 })

const metrics = computed(() => {
  const all = [
    { key: 'sign_amount', title: '签约额' },
    { key: 'sign_count', title: '签约份数' },
    { key: 'pay_amount', title: '到账额' },
  ]
  return all.filter(m => !(props.monthly.sign_available === false && m.key.startsWith('sign')) && nonzero(rows.value, m.key).length > 0)
    .sort((a, b) => Number(nonzero(rows.value, b.key).length > 1) - Number(nonzero(rows.value, a.key).length > 1))
})
const currentMetric = computed(() => metrics.value.find(m => m.key === choice.value) || metrics.value[0])
const metric = computed(() => currentMetric.value?.key)
const metricTitle = computed(() => currentMetric.value?.title)
const samples = computed(() => nonzero(rows.value, metric.value))
const peak = computed(() => samples.value.reduce((top, r) => !top || Number(r[metric.value]) > Number(top[metric.value]) ? r : top, null))
const unit = computed(() => metric.value === 'sign_count' ? '份' : samples.value.some(r => Math.abs(r[metric.value]) >= 10000) ? '万元' : '元')
const chart = computed(() => trend(rows.value, metric.value, period.value, props.dark))

const groups = computed(() => groupOptions(sign.value, rows.value, period.value))
const group = computed(() => groups.value.find(g => g.field === dimension.value) || groups.value[0])
const segments = computed(() => {
  const total = numeric(sign.value.year.amount)
  return (group.value?.items || []).map((item, i) => ({ ...item,
    color: colors.value[i % colors.value.length], share: total > 0 && known(item.amount) ? Number(item.amount) / total : null }))
})
const canDonut = computed(() => segments.value.filter(r => r.share > 0).length >= 2 && !segments.value.some(r => r.share < 0)
  && Math.abs(segments.value.reduce((s, r) => s + (r.share || 0), 0) - 1) < 1e-6)
const selected = computed(() => hovered.value < segments.value.length ? hovered.value : 0)
const focus = computed(() => segments.value[selected.value])
const summary = computed(() => segments.value.map(r => r.name + ' ' + percent(r.share, 1)).join('，'))
const ring = computed(() => {
  let pos = 0
  const stops = segments.value.filter(row => row.share > 0).map(row => {
    const from = pos
    pos += row.share * 100
    return row.color + ' ' + from + '% ' + pos + '%'
  })
  return 'conic-gradient(' + stops.join(',') + ')'
})
function pickGroup(row, index) { hovered.value = index; go(row.drill) }

const cashMetrics = computed(() => {
  const data = pay.value
  const list = [{ label: '当月实际到账', value: data.amount,
    detail: known(data.count) ? data.count + ' 笔' : known(data.today?.amount) ? '当日 ' + amount(data.today.amount) + ' · ' + data.today.count + ' 笔' : '' }]
  if (data.target > 0) list.push({ label: '回款目标', value: data.target, detail: known(data.gap) ? (data.gap < 0 ? '超出 ' : '差额 ') + amount(Math.abs(data.gap)) : '' })
  if (known(data.planned_amount)) list.push({ label: '当月预估', value: data.planned_amount, detail: known(data.planned_count) ? data.planned_count + ' 条' : '' })
  if (known(data.next_planned_amount)) list.push({ label: data.next_period + ' 预估', value: data.next_planned_amount,
    detail: known(data.next_planned_count) ? data.next_planned_count + ' 条' : '' })
  if (list.length === 1 && latest.value && latest.value.month !== period.value) list.push({ label: latest.value.month + ' 已核实回款', value: latest.value.pay_amount,
    detail: known(latest.value.pay_count) ? latest.value.pay_count + ' 笔' : '' })
  return list
})
const latest = computed(() => receipts.value.filter(r => r.month <= period.value).at(-1))
const currentReceipt = computed(() => rows.value.find(r => r.month === inspected.value) || latest.value || rows.value.find(r => r.month === period.value))
const lineBars = computed(() => (pay.value.by_line || []).filter(r => Number(r.amount) || Number(r.target)).length > 1)
const daily = computed(() => {
  const data = (pay.value.daily?.actual || []).filter(known).map(Number)
  return data.length > 1 && (new Set(data).size > 1 || (data[0] > 0 && pay.value.target > 0))
})
</script>

<style scoped>
.insights {
  --paper: #fff; --ink: #172c50; --text: #344965; --muted: #66738a; --soft: #f0f4fa; --line: #e3e9f1;
  --brand: #254791; --positive: #15796c; --tint: #e3f3ed;
  display: grid; grid-template-columns: minmax(0, 1.5fr) minmax(360px, 1fr); gap: 16px; margin-top: 16px;
}
.insights.dark {
  --paper: #192e52; --ink: #f4f8ff; --text: #dfeafd; --muted: #aec2dc; --soft: #263f65; --line: #324d73;
  --brand: #accbff; --positive: #76e1ca; --tint: #1f4d58; margin: 0; gap: 14px;
}
.insight {
  min-width: 0; background: var(--paper); border: 1px solid var(--line); border-radius: 14px;
  padding: 18px 20px; display: flex; flex-direction: column; color: var(--text); container-type: inline-size;
  box-shadow: 0 2px 5px #132e4e05; font-size: 13px;
}
.insight.lit { border-color: #82afe9; }
.insight.wide { grid-column: 1 / -1; }
header, .context, footer, .month-heading, .cash-note {
  display: flex; gap: 8px; justify-content: space-between; align-items: center; flex-wrap: wrap;
  color: var(--muted); font-size: 12px; line-height: 1.6;
}
h3 { font-size: 16px; margin: 0; color: var(--ink); font-weight: 650; }
header { min-height: 30px; }
.context { margin: 8px 0 13px; }
footer { margin-top: auto; padding-top: 10px; border-top: 1px solid var(--line); }
b { color: var(--ink); font-weight: 600; }
button, select { font: inherit; color: inherit; cursor: pointer; border: 0; background: transparent; padding: 0; }
button:focus-visible, select:focus-visible { outline: 2px solid var(--brand); outline-offset: 1px; }
.more { color: var(--brand); font-size: 12px; font-weight: 550; height: 25px; }
.more:hover { text-decoration: underline; }
.switch { display: flex; background: var(--soft); padding: 3px; border-radius: 8px; }
.switch button { padding: 3px 10px; font-weight: 550; border-radius: 6px; }
.switch button[aria-pressed=true] { color: var(--brand); background: var(--paper); box-shadow: 0 1px 3px #122a5224; }
select { padding: 4px 7px; color: var(--text); border: 1px solid var(--line); border-radius: 7px; background: var(--paper); }
.matrix { margin-top: 8px; overflow: auto; max-height: 265px; }
table { width: 100%; text-align: right; border-collapse: collapse; font-size: 12px; white-space: nowrap; }
th,td { padding: 5px 7px; border-bottom: 1px solid var(--line); }
th { position: sticky; top: 0; background: var(--paper); }
tr.current { background: var(--soft); }
.single { flex: 1; display: flex; min-height: 112px; flex-direction: column; justify-content: center; padding: 14px 0; }
.single b { font-size: 18px; line-height: 1.45; }
.single p { color: var(--muted); margin: 8px 0; line-height: 1.7; }
.mix-body { flex: 1; display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 2px 0 9px; }
.ring { flex: none; aspect-ratio: 1; width: 122px; border-radius: 50%; display: grid; place-items: center; }
.ring span { width: 75%; height: 75%; border-radius: inherit; background: var(--paper); display: flex;
  flex-direction: column; gap: 5px; align-items: center; justify-content: center; }
.ring strong { font-size: 19px; color: var(--ink); line-height: 1.1; }
.ring small { max-width: 80%; text-align: center; font-size: 11px; white-space: nowrap; text-overflow: ellipsis; overflow: hidden; }
.legend { width: 100%; min-width: 0; flex: 1; max-height: 127px; overflow-y: auto; align-self: center; }
.legend button { display: grid; grid-template-columns: 8px minmax(0, 1fr) auto auto; width: 100%; gap: 7px; align-items: center;
  text-align: left; padding: 6px; font-size: 12px; border-radius: 7px; }
.legend button:hover, .legend .focused { background: var(--soft); }
.legend button i { width: 8px; height: 8px; border-radius: 3px; }
.legend button span { text-overflow: ellipsis; white-space: nowrap; overflow: hidden; }
.legend button small, .stages small { font-size: 12px; color: var(--muted); min-width: 44px; text-align: right; }
.legend.full { max-height: 235px; margin:auto; }
.mix footer span { min-width: 0; overflow-wrap: anywhere; }
.cash-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(124px, 100%), 1fr)); gap: 14px;
  padding: 4px 0 18px; border-bottom: 1px solid var(--line); }
.cash-metrics > div { display: flex; flex-direction: column; gap: 6px; }
.cash-metrics span, .cash-metrics small { font-size: 12px; color: var(--muted); }
.cash-metrics strong { font-size: 19px; color: var(--ink); font-weight: 600; overflow-wrap: anywhere; }
.cash-metrics .absent { color: var(--muted); font-weight: 500; }
.month-heading { margin-top: 15px; }
.months { display: grid; grid-template-columns: repeat(12, minmax(0, 1fr)); gap: 4px; margin: 10px 0; }
.months button { min-height: 32px; background: var(--soft); color: var(--muted); border-radius: 5px; font-size: 11px; }
.months button.reported { background: var(--tint); color: var(--positive); font-weight: 600; }
.months button.inspected { box-shadow: inset 0 0 0 1px currentColor; }
.cash-note b { font-size: 13px; }
.note { margin: 8px 0 0; font-size: 12px; color: var(--muted); line-height: 1.6; overflow-wrap: anywhere; }
.stages { flex: 1; display: grid; gap: 1px; align-content: center; max-height: 202px; overflow-y: auto; align-content: safe center; }
.stages button { display: grid; grid-template-columns: 26% 1fr auto 46px; align-items: center; text-align: left;
  gap: 8px; padding: 8px 1px; border-radius: 6px; }
.stages button:disabled { cursor: default; }
.stages button:not(:disabled):hover { color: var(--brand); background: var(--soft); }
.stages button > span:first-child { overflow-wrap: anywhere; }
.track { height: 10px; background: var(--soft); border-radius: 4px; overflow: hidden; }
.track i { display: block; height: 100%; border-radius: inherit; }
.stages b { text-align: right; min-width: 24px; }
@container (min-width: 405px) {
  .mix-body { flex-direction: row; gap: 16px; }
  .ring { width: min(40cqw, 180px); }
  .ring strong { font-size: 23px; }
  .legend { max-height: 235px; }
  .legend button { padding: 9px 6px; }
}
@container (max-width: 500px) {
  .months { grid-template-columns: repeat(6, minmax(0, 1fr)); }
  .cash-metrics { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 10px; }
  .cash-metrics strong { font-size: 16px; }
}
@media (max-width: 1100px) {
  .insights { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 820px) {
  .insights { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .insight { padding: 14px; }
}
</style>
