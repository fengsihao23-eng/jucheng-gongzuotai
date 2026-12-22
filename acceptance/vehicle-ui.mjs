// 使用本地模拟接口，覆盖审批、权限、手机和写入流程。不读取真实车辆档案。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const WEB = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(WEB).hostname))
const OUT = process.env.OUT || '/tmp/vehicle-ui'
fs.mkdirSync(OUT,{recursive:true})
const browser = await chromium.launch({channel:'chrome', headless:true})
const ctx = await browser.newContext({viewport:{width:1440,height:995},locale:'zh-CN'})
await ctx.addInitScript(()=>localStorage.setItem('jc_token','synthetic-fixture-only'))
const cars = ['粤Q·A1368','粤Q·D5520','粤Q·B1368','粤Q·CY198'].map((plate,i)=>({
  id:i+1, plate:plate.replace('·',''), keeper_id:1, keeper_name:'示例专员', dept_name:'综合管理部', model:['商务车','新能源轿车','越野车','小型轿车'][i],
  insurance_due:'2027-04-01', inspection_due:i===1?'2026-12-21':'2027-09-12', service_due:'2027-01-22', next_service_km:45000+i*2000,
  odometer:44600-i*10, remind_days:30, remind_km:500, can_receive_alerts:i!==2, active:i!==3, revision:1,
}))
const alerts = [
  {vehicle_id:2,plate:cars[1].plate,kind:'inspection',label:'年检',state:'overdue',due_on:'2026-12-21',remaining:-1,unit:'天'},
  {vehicle_id:1,plate:cars[0].plate,kind:'service_km',label:'保养里程',due_km:45000,state:'upcoming',remaining:400,unit:'公里'},
]
const approvals = ['fuel','use','expense','use'].map((kind,i)=>({
  sp_no:'AP-2026-'+(i+1), revision:'opaque-'+i, kind, category:['加油费','用车申请','车辆保险','用车申请'][i],template:'企业微信审批',
  applicant_name:'测试同事', operator:'用车人', vehicle_id:i===0?1:i===3?2:null, vehicle_plate:i===0?cars[0].plate:i===3?cars[1].plate:'', plate:i===3?'5520':'1368',
  status:2, status_name:'已通过', match:i===0||i===3?'auto':'unmatched', occurred_on:'2026-12-10', start_on:'2026-12-10', end_on:'2026-12-11',
  distance_km:120,amount:kind==='fuel'?280:kind==='expense'?2000:null, note:'核对出行与费用明细',
}))
const events = [{id:1,plate:cars[0].plate,vehicle_id:1,kind:'service',occurred_on:'2026-12-11',amount:800,category:'定期保养',note:'更换机油',revision:1,counted:true}]
const writes=[],reads=[],errors=[]
let access='all', canWrite=true, canView=true, failed=false, empty=false, failEvent=false, revision=1, conflict=false
const totals = {expense_total:3080,approved_amount:2280,manual_amount:800,repair_amount:0,service_amount:800,fuel_amount:280,fuel_liters:0,fuel_count:0,use_count:2,approved_uses:2,requested_km:240,approved_km:240,pending_amount:0,unmatched:2}
await ctx.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await ctx.route('**/api/v1/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname.slice(7)
  const ok=data=>route.fulfill({json:{code:0,data}}).catch(()=>{})
  const reject=message=>route.fulfill({json:{code:40901,message}})
  if (path==='/auth/me') return ok({id:1,name:'验收账号',roles:[],dept_name:'人事部',permission_revision:String(revision),data_scope:access,
    menus:['hr'],sections:{hr:canView?['vehicles']:[]},buttons:canWrite?['hr:write']:[]})
  if (path==='/hr/vehicles/export') {
    reads.push(url)
    return route.fulfill({contentType:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',body:'synthetic-export'})
  }
  if (path==='/hr/vehicles' && req.method()==='GET') {
    reads.push(url)
    if(failed)return reject('暂时无法读取车辆')
    const id=Number(url.searchParams.get('vehicle_id'))
    const matches=r=>!empty&&(!id||r.vehicle_id===id)
    const list=approvals.filter(matches), unlinked=list.filter(r=>!r.vehicle_id).length
    return ok({start:url.searchParams.get('start')||'2026-12-01',end:url.searchParams.get('end')||'2026-12-31',can_write:canWrite,data_scope:access,can_match:access==='all'&&canWrite,
      vehicles:empty?[]:cars,keepers:[{id:1,name:'示例专员',dept_name:'综合管理部',can_receive_alerts:true},{id:2,name:'未开通员工',dept_name:'技术部',can_receive_alerts:false}],
      approvals:list,events:events.filter(matches),alerts:alerts.filter(matches),totals:empty?{...totals,expense_total:0,unmatched:0}:{...totals,unmatched:unlinked},
      monthly:[{month:'2026-12',...totals,unmatched:unlinked}],by_vehicle:cars.filter(v=>!id||v.id===id).map((v,i)=>({vehicle_id:v.id,plate:v.plate,...totals,expense_total:[1080,2000,0,0][i],approved_amount:[280,2000,0,0][i],manual_amount:i===0?800:0,use_count:i===1?2:0})),
      sync:{source_count:list.length,last_at:'2026-12-21T10:30:00',enabled:true,unmatched:unlinked}})
  }
  if (path.startsWith('/hr/vehicles') && req.method()!=='GET') {
    const body=req.postDataJSON()
    writes.push({path,body})
    if(conflict)return reject('记录已变更，请刷新并核对后重新提交')
    if(path.includes('/approvals/')) {
      const a=approvals.find(r=>r.sp_no===path.split('/').at(-1))
      Object.assign(a,{vehicle_id:body.vehicle_id,vehicle_plate:cars.find(v=>v.id===body.vehicle_id)?.plate,match:body.vehicle_id?'manual':'unmatched'})
      return ok(a)
    }
    if(path.endsWith('/events')) {
      if(failEvent){failEvent=false;return route.abort()}
      const v=cars.find(c=>c.id===Number(path.split('/').at(-2)))
      const record={...body,vehicle_id:v.id,plate:v.plate,counted:!body.source_sp_no,source_status:2,id:events.length+1,revision:1}
      events.unshift(record)
      if(body.source_sp_no)approvals.find(a=>a.sp_no===body.source_sp_no).event_id=record.id
      if(body.kind==='fuel'){totals.fuel_liters=+body.liters;totals.fuel_count++}
      return ok(record)
    }
    if(path.includes('/events/'))return ok({...body,id:1})
    if(path==='/hr/vehicles') {const v={...body,id:cars.length+1,revision:1};cars.push(v);return ok(v)}
    const v=cars.find(c=>c.id===Number(path.split('/').at(-1)))
    Object.assign(v,body,{revision:v.revision+1})
    return ok(v)
  }
  if(path==='/assistant/catalog')return ok({connectors:[],business_operations:['vehicles.dashboard','vehicles.add_event'],runtime:{available:true}})
  if(path.startsWith('/assistant/'))return ok([])
  return ok({items:[],count:0})
})
const page=await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror', e=>errors.push(e.message))
const check=(name,condition)=>{assert.ok(condition,name);console.log('PASS',name)}
const button=(name,scope=page)=>scope.getByRole('button',{name,exact:true})
const modal=page.locator('.vehicle-editor:visible')
const field=name=>modal.getByLabel(name,{exact:true})
const done=()=>modal.waitFor({state:'hidden'})
const snap=async name=>{await page.waitForTimeout(420);await page.screenshot({path:OUT+'/'+name+'.png'})}
const phoneFits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1 && [...document.querySelectorAll('.fleet,.editor,.vehicle,.records,.sync,.numbers')].every(n=>n.scrollWidth<=n.clientWidth+1))
const refresh=async()=>{revision++;await page.evaluate(()=>window.dispatchEvent(new Event('focus')))}
const row = plate=>page.locator('.vehicle').filter({hasText:plate})
try {
  await page.goto(WEB+'/hr?tab=vehicles')
  await row(cars[0].plate).waitFor()
  await snap('overview')
  check('显示真实提醒、汇总及图表',(await page.locator('.fleet').innerText()).includes('3,080.00') && await page.locator('.notice').count()===2 && await page.locator('.fleet canvas').count()>0)
  await button('待关联 2 笔').click()
  await snap('approvals')
  check('待关联包含用车和费用',(await page.locator('.ledger').innerText()).includes('费用 1 笔') && await page.locator('.records article').count()===2)
  await button('关联车辆').first().click()
  check('同尾号有多个候选，未确认不提交', await modal.locator('.quick button').count()===2 && await button('确认关联',modal).isDisabled() && !writes.length)
  await modal.locator('.quick button').first().click()
  await snap('match')
  await button('确认关联',modal).click()
  await done()
  check('手动关联使用审批版本与目标车辆',writes.at(-1).body.expected_revision==='opaque-1' && writes.at(-1).body.vehicle_id===1)
  await page.locator('.tabs button').first().click()
  await button('补充实加记录').click()
  check('原审批费用锁定且不重复计费',await field('金额').isDisabled() && await field('金额').inputValue()==='280' && (await modal.innerText()).includes('不重复计费'))
  await field('实加油量').fill('31.5')
  failEvent=true
  await button('保存记录').click()
  await modal.getByRole('alert').waitFor()
  await button('保存记录').click()
  await done()
  check('重试沿用同一请求号且只登记一次',writes.at(-1).body.request_id===writes.at(-2).body.request_id && events.length===2 && writes.at(-1).body.source_sp_no==='AP-2026-1')
  await button('费用与里程').click()
  await page.getByText('已由审批计费').waitFor()
  check('补录后显示实加升数和费用来源',(await page.locator('.ledger').innerText()).includes('31.5 升'))
  await button('编辑记录').first().click()
  await field('加油站').fill('示例加油站')
  await button('保存记录').click()
  await done()
  check('修改记录保留原审批及版本',writes.at(-1).body.source_sp_no==='AP-2026-1' && writes.at(-1).body.expected_revision===1)
  await button('月度与单车统计').click()
  await page.locator('.scroll-table').waitFor()
  await snap('stats')
  check('月度与单车统计含申请和实加量',(await page.locator('.scroll-table').innerText()).includes('实加升数') && await page.locator('.fleet canvas').count()===2)
  await button('近半年').click()
  await page.waitForTimeout(250)
  check('月份区间传给接口',reads.at(-1).searchParams.get('start')==='2026-07-01')
  const download=page.waitForEvent('download')
  await button('导出').click()
  check('导出与当前区间一致',(await download).suggestedFilename().endsWith('.xlsx') && reads.at(-1).searchParams.get('start')==='2026-07-01')
  await page.goto(WEB+'/hr?tab=vehicles&vehicle=2')
  await row(cars[1].plate).waitFor()
  check('提醒深链仅显示对应车辆',await page.locator('.vehicle').count()===1 && reads.at(-1).searchParams.get('vehicle_id')==='2')
  await button('停用').click()
  await button('确认停用').click()
  await done()
  await button('启用').waitFor()
  check('停用后不可新增该车事件',!await row(cars[1].plate).getByText('更新里程').count() && writes.at(-1).body.active===false)
  await button('启用').click()
  await button('确认启用').click()
  await done()
  await button('更新里程').click()
  await field('里程表读数').fill('44900')
  await button('保存记录').click()
  await done()
  check('里程记录金额为零',writes.at(-1).body.kind==='mileage' && writes.at(-1).body.amount===0)
  await page.setViewportSize({width:320,height:870})
  await button('保养').click()
  await field('金额').fill('320')
  await field('下次保养里程').fill('51000')
  await snap('phone-service')
  check('窄屏操作弹窗无溢出',await phoneFits())
  await button('保存记录').click()
  await done()
  check('新增保养可同步下次计划',writes.at(-1).body.kind==='service' && writes.at(-1).body.next_service_km===51000)
  await snap('phone')
  check('手机总览无横向溢出',await phoneFits())
  await button('编辑档案').click()
  await field('品牌及车型').fill('新车型')
  conflict=true
  await button('保存档案').click()
  await modal.getByRole('alert').waitFor()
  check('版本冲突保留输入且阻止覆盖',await field('品牌及车型').inputValue()==='新车型' && !await button('保存档案').count())
  conflict=false
  canWrite=false
  await refresh()
  await done()
  await row(cars[1].plate).waitFor()
  check('撤权后不再显示写操作',!await button('登记记录').count() && !await button('编辑档案').count())
  failed=true
  await button('刷新').click()
  await button('重新查询').waitFor()
  check('请求失败移除旧数据',!await page.locator('.vehicle').count())
  failed=false;empty=true
  await button('返回全部车辆').click()
  await page.getByText('暂无可查看的车辆档案').waitFor()
  check('无数据时不显示越权建档入口',!await button('新增第一辆车').count())
  canView=false
  await refresh()
  await page.locator('.fleet').waitFor({state:'detached'})
  check('撤回车辆分区后清空车辆视图',!await page.getByRole('tab',{name:'车辆管理'}).count())
  check('无运行时异常',!errors.length)
} catch (err) {
  console.error(errors)
  await snap('failure')
  throw err
} finally { await browser.close() }
