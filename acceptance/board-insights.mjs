// 全合成经营快照。覆盖回款仅一个月有效、未核实月份、多维度和无记录状态。
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const web = process.env.WEB || 'http://127.0.0.1:17349'
assert(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/board-insights'
fs.mkdirSync(out, { recursive: true })
const route = path => ({ path, query: {} })
const sales = [192, 146, 312, 241, 183, 355, 208, 174, 276, 376, 291, 188]
const counts = [6, 4, 8, 6, 5, 7, 6, 4, 7, 9, 5, 6]
const groups = (field, label, names, amounts) => ({ field, label, items: names.map((name, i) => ({
  name, amount: String(amounts[i] * 10000), count: 5 + i,
  drill: { path: '/contracts', query: { [field]: name } },
})) })
const monthRows = sales.map((n, i) => ({ month: '2026-' + String(i + 1).padStart(2, '0'), sign_amount: n * 10000, sign_count: counts[i],
  pay_amount: i === 0 ? '839395.49' : null, pay_count: i === 0 ? 2 : null }))
const total = sales.reduce((s, n) => s + n, 0)
let mode = 'sparse', counter = 0
function overview(period = '2026-12') {
  const month = Number(period.slice(5))
  const fresh = mode === 'complete', empty = mode === 'empty'
  const pay = empty ? null : fresh ? 3000000 : month === 1 ? '839395.49' : null
  const target = fresh ? 5000000 : null
  const amount = empty ? null : sales.slice(0, month).reduce((s, n) => s + n, 0) * 10000
  const f = (n, count) => ({ amount: empty ? null : n, count, missing_amount: 0, drill: route('/contracts') })
  const split = month === 12 && !empty ? [
    groups('business_line', '业务线', ['数字校园', '智慧安防', '运维服务', '其他'], [1440, 830, 505, total - 2775]),
    groups('region', '区域', ['阳江', '江城', '阳东'], [1200, 1080, total - 2280]),
  ] : []
  const opp = n => ({ count: empty ? 0 : n, amount: null, drill: route('/opportunities') })
  const d = { period, required: 30, submitted: 24, rate: 0.8, missing: [], by_dept: [] }
  return { period, date: period + '-22', _cached_at: '2026-12-22T15:20:00', source: { revision: 'A' },
    can_config_target: true, payment: { period, amount: pay, target, count: pay == null ? null : 2, rate: fresh ? .6 : null,
      gap: fresh ? 2000000 : null, today: { amount: null, count: null }, time_progress: .7,
      target_note: fresh ? null : '回款目标尚未配置', note: pay == null ? '原表尚未登记该月实际到账明细' : '按已核实的到账明细统计',
      by_line: fresh ? [{ name: '学校', amount: 2000000, target: 2000000 }, { name: '运维', amount: 1000000, target: 3000000 }] : [{ name: '原表明确月度回款', amount: pay }],
      daily: { days: ['12-01', '12-02', '12-03'], actual: fresh ? [10, 40, 60] : [null, null, null], target: fresh ? [25, 50, 75] : [null, null, null] },
      planned_amount: empty ? null : '3061500', planned_count: 21, next_period: '2027-01', next_planned_amount: empty ? null : '1824000', next_planned_count: 8, drill: route('/collections') },
    sign: { today: f(180000, 1), month: f(sales[month - 1]*10000, counts[month - 1]), week:f(1190000, 3),
      year: { ...f(amount, 73), breakdowns: split, available: !empty, yoy: null }, items: [] },
    opportunity: { month: opp(32), week: opp(12), drill: route('/opportunities'),
      note: '工单状态按原表分组，未登记商机金额。', funnel: empty ? [] : ['跟进中','已承接','方案报价','合同洽谈','已完成'].map((name,i) =>
        ({ stage: name, name, count:[52,37,22,14,10][i], drill:route('/opportunities') })) },
    tender: { bidding_count:8, building_count:14, alert_count:null, deadline_soon_count:2,
      drill: {building:route('/tender-projects')}, alerts: [], deadlines: [] },
    submission: { weekly: d, monthly:d, drill:route('/submissions') },
    key_projects: { count:0, delayed_count:0, items:[] },
    profit: { week_start:'2026-12-21', week_gross_profit:'120000', gross_margin:.21, gross_profit:'600000', public_expense:8000, top:[] } }
}
const browser = await chromium.launch({channel:'chrome',headless:true})
const context = await browser.newContext({locale:'zh-CN',reducedMotion:'reduce',timezoneId:'Asia/Shanghai'})
const page = await context.newPage()
const errors = []
page.on('pageerror', e => errors.push(e.message))
await page.clock.setFixedTime(new Date('2026-12-22T14:00:00+08:00'))
await page.addInitScript(()=>localStorage.setItem('jc_token','synthetic-only'))
await page.route('**/*',r=>{
  const url = new URL(r.request().url())
  if(url.origin !== new URL(web).origin) return r.abort()
  const ok = data => r.fulfill({json:{code:0,data}})
  if(url.pathname==='/health')return ok({mode:'mock',status:'ok'})
  if(!url.pathname.startsWith('/api/'))return r.continue()
  const key=url.pathname.slice(7)
  if(key==='/auth/me')return ok({id:1,name:'本地验收',menus:['board','portal','contracts','opportunities','technical_orders','collections','tender_projects'],buttons:['board:target']})
  if(key==='/board/overview'){counter++;return ok(overview(url.searchParams.get('period')||undefined))}
  if(key==='/board/monthly')return ok({year:2026,source_revision:'A',sign_available:mode!=='empty',
    months:mode==='empty'?[]:monthRows,totals:{sign_amount:mode==='empty'?null:total*1e4,pay_amount:mode==='empty'?null:'839395.49'}})
  if(key==='/board/compare')return ok({metric:'sign',a:{period:'2026-12',value:1880000},b:{period:'2026-11',value:2910000},diff:-1030000,change_rate:-.35,conclusion:'测试数据'})
  if(key==='/portal/cards')return ok({cards:[],user:{name:'测试',roles:[]}})
  if(key==='/portal/work')return ok({items:[],stats:{},tasks:[],projects:[]})
  if(key==='/assistant/sessions'||key==='/assistant/tasks')return ok([])
  return ok({items:[],count:0})
})
page.setDefaultTimeout(7000)
const button = name=>page.getByRole('button',{name,exact:true}).first()
async function capture(name,width,dark=false){
  await page.setViewportSize({width,height:width>800?1050:844})
  await page.goto(web+(dark?'/board/screen':'/board'))
  await page.locator('.insights').waitFor()
  await page.locator('.insights').evaluate(async () => {await document.fonts.ready})
  await page.waitForTimeout(600)
  const overflow = await page.evaluate(()=>({width:innerWidth,total:document.documentElement.scrollWidth,cards:
    [...document.querySelectorAll('.insight,.kpi,.kpis,.board-page .jc-grid')].filter(n=>n.scrollWidth>n.clientWidth+1).map(n=>n.className)}))
  assert.ok(overflow.total<=overflow.width+1,JSON.stringify(overflow))
  assert.deepEqual(overflow.cards,[])
  assert.equal(await page.locator('.history canvas').count(), mode==='empty'?0:1)
  await page.screenshot({path:out+'/'+name+'.png',fullPage:width<800})
  console.log('PASS',name)
}
try {
  await capture('desktop',1440)
  assert.equal(await page.locator('.months .reported').count(),1)
  assert.equal(await page.locator('.insights > .insight').count(),4)
  assert.match(await page.locator('.cash-note').innerText(),/839,395\.49/)
  await button('签约份数').click()
  assert.equal(await button('签约份数').getAttribute('aria-pressed'),'true')
  await page.getByLabel('签约构成维度').selectOption('region')
  await page.locator('.legend').getByText('江城',{exact:true}).waitFor()
  await button('月度明细').click()
  assert.equal(await page.locator('.matrix tbody tr').count(),12)
  const old=counter
  await page.locator('.months button').first().click()
  await page.locator('.cash .context').getByText(/2026-01/).waitFor()
  assert(counter>old)
  await capture('mobile',360)
  await capture('screen',1440,true)
  await capture('screen-mobile',320,true)
  mode='complete'
  await capture('complete',1280)
  assert.equal(await page.locator('.insights > .insight').count(),6)
  mode='empty'
  await capture('empty',390)
  assert.doesNotMatch(await page.locator('.insights').innerText(),/NaN|undefined|Infinity/)
  assert.deepEqual(errors,[])
  await page.goto(web+'/')
  await page.locator('.portal-header').waitFor()
  assert.equal(await page.locator('.portal-header').getByText('技术部工单').count(),0)
  console.log('PASS 工作台标题已移除快捷按钮')
} finally {await browser.close()}
