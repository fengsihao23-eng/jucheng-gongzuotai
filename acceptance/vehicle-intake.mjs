// 仅在本机模拟授权、自动建档、补全、归属冲突和回执。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const WEB = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(WEB).hostname))
const OUT = process.env.OUT || '/tmp/vehicle-intake'
fs.mkdirSync(OUT, { recursive:true })
const browser = await chromium.launch({channel:'chrome', headless:true})
const ctx = await browser.newContext({ viewport:{width:1400,height:950}, locale:'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token','synthetic-only'))
const data = {
  start:'2026-12-01', end:'2026-12-31', vehicles:['粤QY1258','粤QH1258','粤QB3328'].map((plate,i) => ({
    id:i+1, plate, model:i ? '商务车' : '', keeper_id:i ? i+11 : null, keeper_name:i ? '示例员工' + i : '待确认',
    active:true, auto_created:i===0, can_receive_alerts:i!==0, odometer:i ? 8700 : null, revision:2,
    service_due:'2027-02-15', insurance_due:i ? '2027-02-10' : null, inspection_due:i ? '2027-05-10' : null, remind_days:30, remind_km:500,
  })),
  keepers:[{id:12,name:'示例员工1',dept_name:'示范部门',can_receive_alerts:true},{id:13,name:'示例员工2',dept_name:'示范部门',can_receive_alerts:false}],
  alerts:[], monthly:[], by_vehicle:[], events:[], totals:{expense_total:0,fuel_count:0,fuel_liters:0,fuel_amount:0,use_count:4,approved_uses:3,requested_km:380,unmatched:3},
  sync:{enabled:true,source_count:5},
}
const entry = (id, plate) => ({sp_no:'SP-'+id, plate, category:'出差用车', kind:'use',match:'unmatched',applicant_name:'测试员工'+id,
  occurred_on:'2026-12-12',odometer:15350, note:'业务走访',revision:'v-'+id,status:2,status_name:'已通过'})
const groups=[
  {kind:'profile',key:'first',version:'rev-1',plate:'粤QY1258',vehicle_id:1,title:'补全粤QY1258档案',missing:['责任人','当前里程','年检'],
    reason:'完整车牌已自动建档，以下资料待核对。',suggestions:{keeper_id:12,odometer:15350},sources:[entry(1,'粤QY1258')]},
  {kind:'suffix',key:'second',version:'rev-2',title:'尾号 1258',plate:'1258',reason:'同一尾号存在多辆车，请逐笔核对。',candidate_ids:[1,2],sources:[entry(2,'1258'),entry(3,'1258')]},
  {kind:'unknown',key:'third',version:'rev-3',title:'未识别车牌',plate:'',reason:'审批缺少有效车牌',sources:[entry(4,''),entry(5,'')]},
  {kind:'conflict',key:'fourth',version:'rev-4',title:'车牌信息冲突',plate:'',reason:'存在矛盾车牌',sources:[entry(6,''),entry(7,'')]},
]
const errors = [], reads = [], writes = [], shared = []
let allow = true, scope='all', authRevision = 1, stale = false
const root = '/hr/vehicles', path = root + '/intake'
await ctx.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await ctx.route('**/api/v1/**',async r=>{
  const req = r.request(), key = new URL(req.url()).pathname.slice(7)
  const ok = value=>r.fulfill({json:{code:0,data:value}}).catch(()=>{})
  if (key==='/auth/me')return ok({id:12,name:'演示人员',roles:[],menus:['hr'],sections:{hr:['vehicles']},buttons:allow?['hr:write']:[],data_scope:scope,permission_revision:String(authRevision)})
  if (req.method()==='GET') reads.push(key)
  if (key===root) return ok({...data,can_write:allow,can_match:allow&&scope==='all',approvals:[...groups.flatMap(g=>g.sources), ...shared]})
  if (key===path || key===path+'/run') {
    if (req.method()==='POST') writes.push([key,req.postDataJSON()])
    return ok({created:0,auto_total:1,linked:5,unresolved:groups.filter(g=>g.kind!=='profile').flatMap(g=>g.sources).length,groups})
  }
  if (key===path+'/confirm') {
    const body=req.postDataJSON()
    writes.push([key,body])
    if (stale) return r.fulfill({json:{code:40901,message:'审批有变化，请刷新清单'}})
    const index=groups.findIndex(g=>g.key===body.key)
    const group=groups[index]
    if (group.kind==='profile') {
      Object.assign(data.vehicles[0],body.fields,{keeper_name:'示例员工1'})
      groups.splice(index,1)
    } else {
      if (body.keep_unassigned) shared.push(...group.sources.filter(s=>body.source_numbers.includes(s.sp_no)).map(s=>({...s,match:'shared'})))
      group.sources=group.sources.filter(s=>!body.source_numbers.includes(s.sp_no))
      group.version+='-changed'
      if (!group.sources.length) groups.splice(index,1)
    }
    if (body.keep_unassigned) return ok({vehicle_id:null, linked:0, kept:body.source_numbers.length})
    return ok({vehicle_id:body.vehicle_id || 5,linked:body.source_numbers.length})
  }
  if (key===root+'/1') {writes.push([key,req.postDataJSON()]);return ok(data.vehicles[0])}
  return ok({items:[],count:0})
})
const page=await ctx.newPage()
page.on('pageerror',e=>errors.push(e.message))
page.setDefaultTimeout(6000)
const dialog = page.locator('.intake-dialog:visible')
const button = (name,target=page)=>target.getByRole('button',{name,exact:true})
const field = name=>dialog.getByLabel(name,{exact:true})
const snap=async name=>{await page.waitForTimeout(380);await page.screenshot({path:OUT+'/intake-'+name+'.png'})}
const check=(name,ok)=>{assert.ok(ok,name); console.log('PASS',name)}
const fits = () => page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth && [...document.querySelectorAll('.intake-dialog,.intake-strip,.review .body,.review .scroll,.review footer')].every(n=>n.scrollWidth<=n.clientWidth+1))
const refresh=async()=>{authRevision++;await page.evaluate(()=>window.dispatchEvent(new Event('focus')))}
try {
  await page.goto(WEB+'/hr?tab=vehicles')
  await dialog.waitFor()
  check('进入首屏只读查询，不自动提交',!writes.length&&reads.includes(path))
  check('自动档案未确认的责任人与里程不会填登录人或零',!(await field('当前里程（公里）').inputValue())&&await button('确认补充',dialog).isDisabled())
  check('不开放修改已有保养日期',!await field('下次保养日期').count())
  await button('稍后处理',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await page.reload()
  await button('补充档案资料').waitFor()
  check('同账号同版本稍后处理后刷新不再弹出', !await dialog.count() && !await page.evaluate(()=>JSON.stringify(sessionStorage).includes('粤QY1258')))
  await page.locator('.vehicle').first().getByText('里程待补充').waitFor()
  await snap('dashboard')
  await button('编辑档案').first().click()
  const editor=page.locator('.vehicle-editor:visible')
  await button('保存档案',editor).click()
  await editor.waitFor({state:'hidden'})
  check('原有缺失值编辑保存后仍为 null',writes.at(-1)[1].odometer===null && writes.at(-1)[1].keeper_id===null)
  await button('核对归属 6 笔').click()
  await button('选择已有车辆',dialog).waitFor()
  check('顶部直接进入待关联组，不经过档案补充', await field('关联审批 SP-2').isVisible())
  await button('稍后处理',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await button('补充档案资料').click()
  await dialog.locator('.suggestion').first().click()
  await dialog.locator('.suggestion').last().click()
  await field('年检到期日').fill('2027-09-25')
  await snap('fields')
  await button('确认补充',dialog).click()
  await button('选择已有车辆',dialog).waitFor()
  const first = writes.at(-1)[1]
  check('只补空字段、发送原版本，不传审批编号',first.version==='rev-1' && first.vehicle_id===1 && first.source_numbers.length===0 &&
    first.fields.keeper_id===12 && first.fields.odometer===15350 && first.fields.inspection_due==='2027-09-25' && !('service_due' in first.fields))
  check('刷新仪表板和待核对清单',reads.filter(v=>v===root).length>=3 && reads.filter(v=>v===path).length>=3)
  check('多辆候选时没有默认关联',await button('确认关联',dialog).isDisabled() && await dialog.locator('.candidates button').count()===2)
  await field('关联审批 SP-2').check()
  await dialog.locator('.candidates button').last().click()
  await snap('suffix')
  await button('确认关联',dialog).click()
  await field('关联审批 SP-2').waitFor({state:'detached'})
  check('同尾号只提交明确选择的单据',writes.at(-1)[1].vehicle_id===2 && writes.at(-1)[1].source_numbers.join()==='SP-2')
  await button('下一组',dialog).click()
  check('无车牌组不预选任何审批',!await dialog.locator('input:checked').count())
  await field('关联审批 SP-4').check()
  await button('补全车牌并建档',dialog).click()
  await field('完整车牌号').fill('粤QY1258')
  check('完整车牌重复时不能另建',await button('建档并关联',dialog).isDisabled())
  await page.setViewportSize({width:320,height:790})
  await field('完整车牌号').fill('粤QG5972')
  await snap('mobile')
  check('手机宽 320px 无横向溢出',await fits())
  stale = true
  await button('建档并关联',dialog).click()
  await dialog.getByRole('alert').waitFor()
  check('冲突保留草稿并停止提交',await field('完整车牌号').inputValue()==='粤QG5972' && await button('刷新清单',dialog).isVisible())
  stale = false
  await button('刷新清单',dialog).click()
  await field('关联审批 SP-4').check()
  await button('补全车牌并建档',dialog).click()
  await field('完整车牌号').fill('粤QG5972')
  await button('建档并关联',dialog).click()
  await field('关联审批 SP-4').waitFor({state:'detached'})
  check('缺资料可暂缓，按选择新建并关联',writes.at(-1)[1].vehicle_id===null && writes.at(-1)[1].fields.plate==='粤QG5972' && Object.keys(writes.at(-1)[1].fields).length===1)
  await button('下一组',dialog).click()
  check('冲突组不预选任何审批',!await dialog.locator('input:checked').count())
  await field('关联审批 SP-6').check()
  await button('不指定单车',dialog).click()
  await button('确认不指定单车',dialog).click()
  await field('关联审批 SP-6').waitFor({state:'detached'})
  check('共用只保留选择项，不会建车或写入字段', writes.at(-1)[1].keep_unassigned===true && writes.at(-1)[1].source_numbers.join()==='SP-6' &&
    writes.at(-1)[1].vehicle_id===null && !Object.keys(writes.at(-1)[1].fields).length)
  await button('稍后处理',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await button('用车与费用审批').click()
  await page.locator('.tabs button').filter({hasText:'共用'}).click()
  check('共用费用可单独查找，保留更改关联入口',await page.locator('.ledger article').count()===1 && await button('更改关联').isVisible())
  await button('更改关联').click()
  await editor.waitFor()
  await button('取消',editor).click()
  await editor.waitFor({state:'hidden'})
  await page.locator('.tabs button').filter({hasText:'待关联'}).click()
  check('待关联不再包含共用，能从单笔进入相关组',!(await page.locator('.ledger').innerText()).includes('SP-6') && await button('按组核对').count()>0)
  await button('按组核对').first().click()
  await dialog.waitFor()
  await button('稍后处理',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await button('小聚整理').click()
  await dialog.waitFor()
  check('主动整理才调用 run',writes.filter(([p])=>p.endsWith('/run')).length===1)
  scope='dept'
  const before=reads.filter(k=>k===path).length
  await refresh()
  await dialog.waitFor({state:'hidden'})
  await page.locator('.vehicle').first().waitFor()
  check('部门权限不读取跨部门核对清单',!await page.locator('.intake-strip').count() && reads.filter(k=>k===path).length===before)
  allow=false
  await refresh()
  await button('新增车辆').waitFor({state:'detached'})
  check('权限撤销后不再提供补全入口',!await button('补充档案资料').count())
  check('无浏览器脚本错误',!errors.length)
} catch(e) {
  console.log(errors)
  await snap('failure')
  throw e
} finally {await browser.close()}
