<template>
  <div class="analytics">
    <Panel title="费用与用车">
      <template #extra>
        <el-segmented v-model="group" :options="choices" size="small" aria-label="统计分组" />
      </template>
      <Chart :option="option" :empty="!rows.length || !rows.some(r => +r.expense_total || +r.use_count)" height="244px" empty-text="本期暂无费用或用车申请" />
      <p>费用合计来自已计费审批及独立实录。关联同一笔费用后，只计一次。</p>
    </Panel>
    <Panel v-if="!full" title="提醒日程">
      <template #extra>
        <button v-if="alerts.length > 4" class="link" type="button" @click="expanded = !expanded">{{ expanded ? '收起' : '查看全部 ' + alerts.length + ' 项' }}</button>
      </template>
      <div v-if="!alerts.length" class="caught">
        <el-icon><CircleCheck /></el-icon>
        <b>暂无到期提醒</b>
        <p>已设置的保险、年检与保养计划会在临期时显示。</p>
      </div>
      <template v-else>
        <button v-for="a in expanded ? alerts : alerts.slice(0,4)" :key="a.vehicle_id+':'+a.kind" type="button" class="notice"
          :title="a.message" @click="emit('open', a.vehicle_id)">
          <span class="alert-symbol" :class="noticeTone(a)"><el-icon><component :is="icon(a.kind)" /></el-icon></span>
          <span><b>{{ a.plate }} · {{ a.label }}</b><small>{{ a.due_on || km(a.due_km) }}</small></span>
          <span class="state" :class="noticeTone(a)">{{ alertText(a) }}</span>
        </button>
        <p>显示当前提醒，不受统计日期限制。</p>
      </template>
    </Panel>
    <Panel v-else title="费用构成">
      <Chart :option="breakdown" :empty="!Number(data.totals.expense_total)" height="244px" empty-text="本期暂无已计费用" />
      <p>已计费审批 {{ money(data.totals.approved_amount) }} · 独立实录 {{ money(data.totals.manual_amount) }}</p>
    </Panel>
    <Panel v-if="full" class="details" :title="group === 'vehicle' ? '按车统计' : '按月统计'" :padding="false">
      <template #extra><el-segmented v-model="group" :options="choices" size="small" aria-label="明细分组" /></template>
      <div class="scroll-table" role="region" tabindex="0" aria-label="车辆费用与用车统计明细">
        <table>
          <thead><tr><th>{{ group === 'vehicle' ? '车牌' : '月份' }}</th><th v-for="m in metrics" :key="m[0]">{{ m[1] }}</th></tr></thead>
          <tbody>
            <tr v-for="r in rows" :key="r.month || r.vehicle_id || r.plate">
              <th><button v-if="r.vehicle_id && group === 'vehicle'" type="button" class="link" @click="emit('open',r.vehicle_id)">{{ r.plate }}</button><template v-else>{{ r.month || r.plate || '待关联' }}</template></th>
              <td v-for="[key, , moneyField] in metrics" :key="key">{{ moneyField ? money(r[key]) : count(r[key]) }}</td>
            </tr>
          </tbody>
          <tfoot><tr><th>合计</th><td v-for="[key, , moneyField] in metrics" :key="key">{{ moneyField ? money(data.totals[key]) : count(data.totals[key]) }}</td></tr></tfoot>
        </table>
      </div>
    </Panel>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { CircleCheck, Calendar, Odometer, Tickets, Tools } from '@element-plus/icons-vue'
import { money } from '@/utils/format'
import { baseGrid, wanAxis } from '@/utils/chart'
import { alertText, count, km, noticeTone } from './fleet'

const props = defineProps({ data: Object, alerts: Array, full: Boolean })
const emit = defineEmits(['open'])
const group = ref(props.data.monthly.length > 1 ? 'month' : 'vehicle'), expanded = ref(false)
const choices = [{label:'按月',value:'month'}, {label:'按车',value:'vehicle'}]
const rows = computed(() => group.value === 'vehicle' ? props.data.by_vehicle : props.data.monthly)
const icon = kind => ({ insurance:Tickets, inspection:Calendar, service:Tools, service_km:Odometer })[kind] || Calendar
const metrics = [
  ['expense_total','费用合计',true], ['approved_amount','审批计费',true], ['manual_amount','独立实录',true],
  ['fuel_amount','加油费',true], ['service_amount','保养费',true], ['repair_amount','维修费',true],
  ['fuel_count','实加次数'], ['fuel_liters','实加升数'], ['use_count','用车申请'], ['approved_uses','通过次数'],
  ['pending_uses','审批中用车'], ['requested_km','申请公里'], ['approved_km','已批公里'],
  ['fuel_requests','加油申请'], ['approved_fuel_requests','加油通过'], ['other_amount','其他费用',true], ['pending_amount','审批中',true], ['unmatched','待关联'],
]
const option = computed(() => {
  const list = rows.value
  const zoom = list.length > 10
  return {
    grid: baseGrid({ top:58, bottom:zoom ? 34 : 5, right:8 }),
    tooltip: { trigger:'axis', renderMode:'richText', confine:true },
    legend: { top:0, left:'center' },
    xAxis: { type:'category', data:list.map(row => row.month || row.plate || '待关联'), axisLabel:{hideOverlap:true} },
    yAxis: [{type:'value',name:'元',...wanAxis}, {type:'value',name:'次',minInterval:1,splitLine:{show:false}}],
    dataZoom: zoom ? [{type:'slider',height:13,bottom:3,startValue:0,endValue:9,brushSelect:false}] : [],
    series: [
      { type:'bar',name:'审批计费',stack:'amount',barMaxWidth:32,data:list.map(r=>+r.approved_amount || 0),color:'#304f95',tooltip:{valueFormatter:v=>money(v)} },
      { type:'bar',name:'独立实录',stack:'amount',barMaxWidth:32,data:list.map(r=>+r.manual_amount || 0),color:'#85a9dd',tooltip:{valueFormatter:v=>money(v)} },
      { type:'line',name:'用车申请',yAxisIndex:1,data:list.map(r=>+r.use_count || 0),color:'#ac742e',symbolSize:7,tooltip:{valueFormatter:v=>count(v)+' 次'} },
    ],
  }
})
const breakdown = computed(() => {
  const t = props.data.totals
  const pieces = [['加油',+t.fuel_amount],['维修',+t.repair_amount],['保养',+t.service_amount]]
  const other = t.other_amount == null ? +t.expense_total - pieces.reduce((sum, [,value]) => sum + (value || 0), 0) : +t.other_amount
  if (other > .005) pieces.push(['其他',other])
  return {
    tooltip: {trigger:'item',renderMode:'richText',confine:true,valueFormatter:v=>money(v)},
    legend:{bottom:0}, series:[{type:'pie',center:['50%','43%'],radius:['43%','70%'],label:{show:false},
      data:pieces.filter(([,v])=>v>0).map(([name,value])=>({name,value}))}],
  }
})
</script>

<style scoped>
.analytics { display: grid; grid-template-columns: minmax(0,1.25fr) minmax(0,1fr); gap: 14px; }
.details { grid-column:1/-1; }
p, small { color: #677081; font-size: 12px; line-height: 1.55; margin: 7px 0 0; }
small { display: block; margin: 2px 0 0; }
button { font: inherit; border: 0; background: transparent; cursor: pointer; padding: 0; }
.link { color: var(--jc-brand); font-size: 13px; }
.link:hover { text-decoration: underline; }
.notice { display:grid; grid-template-columns: 34px minmax(0,1fr) auto; align-items:center; gap:10px; text-align:left; color: var(--jc-ink); width:100%; padding: 9px 0; border-bottom: 1px solid var(--jc-line-2); }
.notice:first-child { padding-top:0; }
.notice:hover b { color:var(--jc-brand); }
.notice b { font-size:13px; font-weight:550; }
.alert-symbol { display:grid; place-items:center; width:34px; height:34px; border-radius:10px; font-size:17px; }
.state { padding:4px 8px; font-size:12px; border-radius:5px; }
.down { background:#fceee9; color:#aa3f2b; }
.warn { background:#fbf3e4; color:#8b591a; }
.caught { display:grid; justify-items:center; align-content:center; padding:20px; text-align:center; min-height:203px; }
.caught .el-icon { font-size:32px; color:var(--jc-up); margin-bottom:10px; }
.scroll-table { overflow:auto; max-width:100%; }
table { white-space:nowrap; width:100%; border-collapse:collapse; font-size:13px; }
td, th { font-weight:400; text-align:right; padding:12px; border-bottom:1px solid var(--jc-line-2); background:#fff; }
th:first-child { text-align:left; position:sticky; left:0; box-shadow:1px 0 var(--jc-line-2); }
thead th,tfoot th,tfoot td { font-weight:550; background:#f8f9fb; }
@container (max-width: 800px) {
  .analytics { grid-template-columns:minmax(0,1fr); }
  .notice { gap:7px; }
}
@container (max-width: 370px) {
  .notice { grid-template-columns:minmax(0,1fr) auto; }
  .alert-symbol { display:none; }
}
</style>
