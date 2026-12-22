<!-- FR-03-06 经营大屏：全屏显示，板块轮播高亮。 -->
<template>
  <div class="screen">
    <header class="hd">
      <div class="l">
        <JcLogo :size="28" inverse :with-text="false" />
        <h1 class="jc-serif">聚成数智 · 经营大屏</h1>
      </div>
      <div class="r">
        <span class="jc-num clock">{{ clock }}</span>
        <span class="muted">更新于 {{ ov ? datetime(ov._cached_at) : '—' }} · 每 2 小时刷新{{ ov?.source?.stale ? ' · 来源同步待检查' : '' }}</span>
        <button class="btn" @click="paused = !paused">{{ paused ? '继续轮播' : '暂停轮播' }}</button>
        <button class="btn" @click="$router.push('/board')">返回</button>
      </div>
    </header>

    <div v-if="problem" class="muted">{{ problem }} <button class="btn" @click="load">刷新</button></div>
    <main v-if="ov" class="body">
      <section class="kpis">
        <div class="k" :class="{ hl: active === 0 }"><span>当月回款</span><b class="jc-num">{{ metricNumber(pay.amount) }}<i>{{ metricUnit(pay.amount) }}</i></b>
          <div v-if="pay.rate != null" class="pg"><em :style="{ width: Math.min(100, num(pay.rate) * 100) + '%' }" /></div>
          <small>{{ !(pay.target > 0) ? (pay.planned_amount != null ? `当月预估 ${wan(pay.planned_amount)}` : '回款目标未配置') : `目标 ${wan(pay.target)} · 达成 ${percent(pay.rate)}` }}</small></div>
        <div class="k" :class="{ hl: active === 2 }"><span>今日签约</span><b class="jc-num">{{ metricNumber(sign.today.amount) }}<i>{{ metricUnit(sign.today.amount) }}</i></b>
          <small v-if="sign.today.available === false">当年签约来源待核对</small>
          <small v-else>{{ sign.today.count }} 份 · 本月 {{ wan(sign.month.amount) }}</small></div>
        <div class="k" :class="{ hl: active === 2 }"><span>年度累计业绩</span><b class="jc-num">{{ metricNumber(sign.year.amount) }}<i>{{ metricUnit(sign.year.amount) }}</i></b>
          <small>{{ sign.year.yoy == null ? (sign.year.available === false ? '来源待核对' : sign.year.count + ' 份合同') : '同比 ' + percent(sign.year.yoy) }}</small></div>
        <div class="k" :class="{ hl: active === 3 }"><span>本月新增商机</span><b class="jc-num">{{ opp.month.count }}<i>个</i></b>
          <small>{{ opp.month.amount == null ? '' : wan(opp.month.amount) + ' · ' }}本周 {{ opp.week.count }} 个</small></div>
        <div class="k" :class="{ hl: active === 4 }"><span>{{ ov.source ? '招标 / 已建设中标待签' : '招标 / 在建' }}</span><b class="jc-num">{{ tender.bidding_count }} / {{ tender.building_count }}</b>
          <small>节点预警 {{ tender.alert_count ?? '未提供' }} · 两周内{{ ov.source ? '开标' : '截标' }} {{ tender.deadline_soon_count }}</small></div>
      </section>

      <BoardInsights :overview="ov" :monthly="monthly" dark :active="active" />
      <section class="grid">
        <div class="card wide" :class="{ hl: active === 1 }">
          <h3>重点项目进展 <small>延期 ▲ {{ kp.delayed_count }} / {{ kp.count }}</small></h3>
          <p v-if="!kp.items.length" class="muted">暂无可见重点项目</p>
          <div v-else class="table-scroll"><table class="tb">
            <thead><tr><th>项目</th><th>当前节点</th><th>状态</th><th>最新进展</th></tr></thead>
            <tbody>
              <tr v-for="r in kp.items" :key="r.project_code" :class="{ alert: r.delayed }">
                <td>{{ r.name }}</td><td>{{ r.current_node }}</td>
                <td><span :class="r.delayed ? 'down' : 'up'">{{ r.delayed ? '延期 ▲' : '正常 ●' }}</span></td>
                <td class="fb">{{ r.latest_feedback?.content || '—' }}</td>
              </tr>
            </tbody>
          </table></div>
        </div>
        <div class="card" :class="{ hl: active === 5 }">
          <h3>本周周报提交率 <small>{{ percent(sub.weekly.rate) }}</small></h3>
          <Chart v-if="sub.weekly.by_dept?.some(d => d.rate != null)" :option="submitOption(sub, true)" height="230px" />
          <p v-else class="muted">本周已提交 {{ sub.weekly.submitted }} 人，应提交 {{ sub.weekly.required }} 人</p>
        </div>
        <div class="card" :class="{ hl: active === 2 }">
          <h3>当月签约 <small>{{ wan(sign.month.amount) }}</small></h3>
          <ul class="ls">
            <li v-if="!sign.items.length" class="muted">本月暂无已登记签约</li>
            <li v-for="c in sign.items.slice(0, 7)" :key="c.id"><span>{{ shortDate(c.sign_date) }} {{ c.customer_name }}</span><b class="jc-num">{{ wan(c.amount) }}</b></li>
          </ul>
        </div>
        <div class="card" :class="{ hl: active === 4 }">
          <h3>招标截止 / 节点预警</h3>
          <ul class="ls">
            <li v-if="!tender.deadlines.length && !tender.alerts.length" class="muted">暂无临期或延期记录</li>
            <li v-for="d in tender.deadlines.slice(0, 4)" :key="d.project_code"><span>{{ d.name }}</span><b :class="{ down: d.urgent }">剩 {{ d.days_left }} 天</b></li>
            <li v-for="a in tender.alerts.slice(0, 3)" :key="a.project_code + a.node_name"><span>{{ a.project_name }} · {{ a.node_name }}</span>
              <b :class="a.type === 'overdue' ? 'down' : 'warn'">{{ a.type === 'overdue' ? '超期' : a.days + ' 天' }}</b></li>
          </ul>
        </div>
        <div class="card">
          <h3>毛利摘要</h3>
          <div class="pf"><div><span>本周毛利</span><b class="jc-num">{{ wan(ov.profit.week_gross_profit) }}</b></div>
            <div><span>累计毛利率</span><b class="jc-num">{{ percent(ov.profit.gross_margin) }}</b></div></div>
        </div>
      </section>
    </main>
    <div v-else-if="!problem" class="loading">加载中…</div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import dayjs from 'dayjs'
import api from '@/api/client'
import { AUTO_REFRESH_MS, useBusinessRefresh } from '@/composables/useBusinessRefresh'
import { datetime, num, percent, shortDate, wan as formatWan } from '@/utils/format'
import { submitOption } from './board-charts'
import BoardInsights from './board/BoardInsights.vue'
import { metricNumber, metricUnit } from './board/series'

const ov = ref(null)
const problem = ref('')
const wan = v => v == null ? '未提供' : formatWan(v)
const monthly = ref(null)
const active = ref(0)
const paused = ref(false)
const clock = ref(dayjs().format('YYYY-MM-DD HH:mm:ss'))
const pay = computed(() => ov.value.payment)
const sign = computed(() => ov.value.sign)
const opp = computed(() => ov.value.opportunity)
const tender = computed(() => ov.value.tender)
const sub = computed(() => ov.value.submission)
const kp = computed(() => ov.value.key_projects)
let t2, t3

async function load() {
  try {
    const [o, m] = await Promise.all([
      api.get('/board/overview', { refresh: 0 }, { silent: !!ov.value }),
      api.get('/board/monthly', {}, { silent: !!monthly.value }),
    ])
    if (o.source?.revision !== m.source_revision && (o.source || m.source_revision)) {
      problem.value = '来源正在更新，请稍后刷新'
      return
    }
    problem.value = ''
    ov.value = o
    monthly.value = m
  } catch { problem.value = '更新未完成，请重试' }
}
onMounted(() => {
  load()
  t2 = setInterval(() => { if (!paused.value) active.value = (active.value + 1) % 6 }, 8000)
  t3 = setInterval(() => (clock.value = dayjs().format('YYYY-MM-DD HH:mm:ss')), 1000)
})
useBusinessRefresh(load, { interval: AUTO_REFRESH_MS })
onBeforeUnmount(() => { clearInterval(t2); clearInterval(t3) })
</script>

<style scoped>
.screen { min-height: 100vh; background: #10223f; color: #e8ecf6; display: flex; flex-direction: column; padding: 18px 24px; }
.hd { display: flex; justify-content: space-between; align-items: center; padding-bottom: 14px; border-bottom: 1px solid rgba(255,255,255,0.12); }
.hd .l { display: flex; align-items: center; gap: 12px; }
.hd h1 { margin: 0; font-size: 24px; color: #fff; }
.hd .r { display: flex; align-items: center; gap: 14px; }
.clock { font-size: 18px; }
.muted { color: #9fadd0; font-size: 12px; }
.btn { background: transparent; color: #e8ecf6; border: 1px solid rgba(255,255,255,0.28); border-radius: 6px; padding: 5px 12px; cursor: pointer; font: inherit; font-size: 13px; }
.btn:hover { border-color: #e8ecf6; }
.body { flex: 1; display: flex; flex-direction: column; gap: 14px; padding-top: 14px; min-height: 0; }
.kpis { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 14px; }
.k, .card { background: #192e52; border: 1px solid rgba(255,255,255,0.08); border-radius: 10px; transition: border-color 0.4s, background 0.4s; }
.k.hl, .card.hl { border-color: #B0894F; background: #1f3370; }
.k { padding: 14px 18px; display: flex; flex-direction: column; gap: 6px; }
.k span { color: #9fadd0; font-size: 13px; }
.k b { font-size: clamp(21px, 2.25vw, 36px); font-weight: 600; color: #fff; line-height: 1.1; }
.k b i { font-style: normal; font-size: 14px; color: #9fadd0; margin-left: 4px; }
.k small { color: #9fadd0; font-size: 12px; }
.pg { height: 5px; background: rgba(255,255,255,0.12); border-radius: 3px; overflow: hidden; }
.pg em { display: block; height: 100%; background: #e8ecf6; }
.grid { flex: 1; display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); grid-auto-rows: auto; gap: 14px; }
.card { padding: 12px 16px; display: flex; flex-direction: column; min-height: 0; }
.card.wide { grid-column: span 2; }
.card h3 { margin: 0 0 8px; font-size: 15px; font-weight: 600; color: #fff; }
.card h3 small { color: #9fadd0; font-weight: 400; margin-left: 6px; }
.ch { flex: 1; min-height: 200px; }
.tb { width: 100%; border-collapse: collapse; font-size: 13px; }
.tb th { text-align: left; color: #9fadd0; font-weight: 400; padding: 6px 8px; border-bottom: 1px solid rgba(255,255,255,0.12); }
.tb td { padding: 7px 8px; border-bottom: 1px solid rgba(255,255,255,0.06); }
.tb tr.alert td { background: rgba(166,61,50,0.16); }
.tb .fb { color: #c9d1e6; max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.down { color: #e8a598; } .up { color: #9fd0b5; } .warn { color: #e2c48e; }
.ls { list-style: none; margin: 0; padding: 0; font-size: 13px; }
.ls li { display: flex; justify-content: space-between; gap: 10px; padding: 7px 0; border-bottom: 1px solid rgba(255,255,255,0.06); }
.ls li span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #c9d1e6; }
.pf { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 8px; }
.pf div { display: flex; flex-direction: column; gap: 6px; }
.pf span { color: #9fadd0; font-size: 13px; }
.pf b { font-size: 30px; color: #fff; }
.loading { flex: 1; display: flex; align-items: center; justify-content: center; color: #9fadd0; }
.hd, .hd .r { flex-wrap: wrap; gap: 10px; }
.k, .card { min-width: 0; overflow-wrap: anywhere; }
.table-scroll { overflow: auto; max-height: 258px; }
.tb { min-width: 570px; }
@media(max-width: 1000px) {
  .kpis, .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .kpis .k:last-child { grid-column: 1 / -1; }
}
@media(max-width: 700px) {
  .screen { padding: 14px; }
  .hd h1 { font-size: 19px; }
  .grid { grid-template-columns: minmax(0, 1fr); }
  .card.wide { grid-column: auto; }
  .k { padding: 12px; }
  .kpis { gap: 8px; }
  .hd .r .muted { order: 1; flex-basis: 100%; }
}
</style>
