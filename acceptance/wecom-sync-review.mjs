// 仅本地模拟模块源、权限及预览回执，不读取正式企微资料。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import fs from 'node:fs'

const WEB=process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(WEB).hostname))
const OUT=process.env.OUT || '/tmp/wecom-sync-review'
fs.mkdirSync(OUT,{recursive:true})
const browser=await chromium.launch({channel:'chrome',headless:true})
const ctx=await browser.newContext({viewport:{width:1366,height:925},locale:'zh-CN'})
await ctx.addInitScript(()=>localStorage.setItem('jc_token','ui-fixture-only'))
const columns=[{id:'a',label:'单号',mappable:true},{id:'b',label:'车牌号',mappable:true}]
const fields=columns.map(({id,label})=>({id,label}))
const root='/wecom-sync/modules/hr', recordPath=root+'/sources/8'
const rol={role:'vehicle',label:'完整车牌号',code:'粤QY1258',path:'/hr?tab=vehicles&vehicle=42'}
const errors=[], queries=[], saves=[], runs=[]
let manager=true, vehicles=true, permission=1
const run={id:22,status:'ready',revision:1,created_at:'2026-12-20T12:10:00',report:{review:2,eligible:1,total:3,fields}}
const source={id:8,mode:'table',kind:'sheet',title:'示例用车登记表',sheet_name:'出行登记',sheet_id:'demo',url:'https://doc.weixin.qq.com/sheet/mock',
  fields,revision:1,published_at:'2026-12-20T12:00:00',mapping:{columns:['a','b'],keys:['a'],links:{vehicle:'b'},fixed:{},header_row:1},audience:[],interval_minutes:120}
const spec={key:'hr',label:'人事中心',group:'人事',path:'/hr',keyword:'车辆'}
const entries=[
  {position:2,status:'review',issues:['完整车牌号格式不符合要求'],values:{a:'演示-001',b:'1258'},links:{}},
  {position:3,status:'review',issues:['同一标识在源表出现多次，请核对重复记录'],values:{a:'演示-002',b:'粤QY1258'},links:{}},
  {position:4,status:'new',issues:[],values:{a:'演示-003',b:'粤QY1258'},links:{vehicle:rol}},
]
const rows=items=>({items,page:1,total:items.length,page_size:20})
await ctx.route('**/health',r=>r.fulfill({json:{status:'ok',mode:'mock'}}))
await ctx.route('**/api/v1/**',r=>{
  const req=r.request(),url=new URL(req.url()),k=url.pathname.slice(7)
  const ok=data=>r.fulfill({json:{code:0,data}}).catch(()=>{})
  queries.push({k,method:req.method(),review:url.searchParams.get('review')})
  if(k==='/auth/me')return ok({id:1,name:'演示人员',roles:[],menus:['hr'],sections:{hr:vehicles?['vehicles']:['attendance']},buttons:[],permission_revision:String(permission)})
  if(k==='/wecom-sync/modules')return ok([spec])
  if(k===root)return ok({...spec,connection:{available:true,identity_verified:true},can_manage:manager,sources:[{...source,can_manage:manager,current_run:run}],departments:[],finance_kinds:{},relations:{contract:'合同编号',vehicle:'完整车牌号'}})
  if(k===recordPath+'/records')return ok(rows([{id:1,position:4,values:{a:'记录号',b:'资料原文'},links:[rol],present:true}]))
  if(k.endsWith('/records/1/related'))return ok(rows([]))
  if(k===recordPath+'/runs'){
    if(req.method()==='POST'){runs.push(req.postDataJSON());return ok(run)}
    return ok(rows([run]))
  }
  if(k===recordPath+'/runs/22')return ok({...run,...rows(entries.filter(item=>url.searchParams.get('review')!=='true'||item.status==='review'))})
  if(k===root+'/analysis')return ok(null)
  if(k===root+'/inspect')return ok({mode:'table',kind:'sheet',title:source.title,sheet_id:'demo',columns,structure:'v1',sample:[entries[0].values],tables:[{id:'demo',name:'出行登记'}]})
  if(k===recordPath+'/mapping'){saves.push(req.postDataJSON());return ok(source)}
  return ok(rows([]))
})
const page=await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror',e=>errors.push(e.message))
const button=(name,root=page)=>root.getByRole('button',{name,exact:true})
const check=(name,ok)=>{assert.ok(ok,name);console.log('PASS',name)}
const snap=async name=>{await page.waitForTimeout(440);await page.screenshot({path:OUT+'/'+name+'.png'})}
const refresh=async()=>{permission++;await page.evaluate(()=>window.dispatchEvent(new Event('focus')))}
const card=page.getByLabel('同步异常核对')
const editor=page.getByRole('dialog',{name:'核对列映射'})
try {
  await page.goto(WEB+'/wecom-sync/hr')
  await card.getByText('2 行数据待核对').waitFor()
  check('已同步页直接显示异常小卡与可发布行数',(await card.innerText()).includes('1 行通过校验'))
  await snap('overview')
  await button('粤QY1258').click()
  const link=page.getByRole('link',{name:'查看工作台业务记录'})
  check('车牌关联跳转使用原有权限范围的档案链接',(await link.getAttribute('href'))==='/hr?tab=vehicles&vehicle=42')
  await page.keyboard.press('Escape')
  await button('查看待核对行',card).click()
  await page.waitForFunction(()=>document.querySelectorAll('.sync-tabs .el-tab-pane:not([style*="display: none"]) .el-table__row').length===2)
  check('按原接口筛选异常行，未触发发布',queries.some(q=>q.k.endsWith('/runs/22')&&q.review==='true')&&!runs.length)
  await button('修改字段映射',card).click()
  await editor.getByText(/不能只填尾号/).waitFor()
  check('进入映射修正后自动检查表头，但不写入',queries.some(q=>q.k.endsWith('/inspect'))&&!saves.length)
  await editor.locator('.mapping-table .el-table__row').filter({hasText:'车牌号'}).locator('.el-select').click()
  await page.getByRole('option',{name:'完整车牌号',exact:true}).waitFor()
  check('可选择完整车牌角色',await page.getByRole('option',{name:'完整车牌号',exact:true}).isVisible())
  await page.keyboard.press('Escape')
  await button('保存映射并读取预览',editor).click()
  await page.waitForFunction(()=>!document.querySelector('.binding'))
  await page.waitForTimeout(400)
  check('保存映射带上版本，随后只重新预览',saves[0].revision===1 && saves[0].mapping.links.vehicle==='b' && runs.length===1 && !runs[0].preview_id)
  await page.setViewportSize({width:320,height:850})
  await button('查看待核对行',card).click()
  await page.getByText('完整车牌号格式不符合要求',{exact:true}).first().waitFor()
  await snap('mobile')
  check('手机展示错误行卡片，异常操作不溢出',await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1 && document.querySelector('.sync-review').scrollWidth<=document.querySelector('.sync-review').clientWidth+1))
  await button('修改字段映射',card).click()
  await editor.getByText(/不能只填尾号/).waitFor()
  await editor.locator('.mapping-cards').scrollIntoViewIfNeeded()
  check('手机按字段编辑，不隐藏关联控件',await editor.getByLabel('关联 车牌号',{exact:true}).isVisible() && !await editor.locator('.mapping-table').count())
  await snap('mapping')
  check('窄屏映射弹窗无横向溢出',await editor.evaluate(n=>n.scrollWidth<=n.clientWidth+1&&n.getBoundingClientRect().right<=innerWidth+1))
  vehicles=false
  await refresh()
  await editor.waitFor({state:'hidden'})
  await button('修改字段映射',card).click()
  await editor.getByText(/不能调整/).waitFor()
  check('车辆分区撤回，已有车辆映射不能被无权限保存',await button('保存映射并读取预览',editor).isDisabled())
  manager=false
  const before=queries.filter(q=>q.k.includes('/runs')).length
  await refresh()
  await card.waitFor({state:'hidden'})
  await editor.waitFor({state:'hidden'})
  await page.getByText('资料原文').first().waitFor()
  check('普通阅读者没有异常清单、管理按钮及车辆链接',!await button('修改字段映射').count() && !await button('绑定资料').count() && !await page.getByText(/完整车牌号 粤/).count() && before===queries.filter(q=>q.k.includes('/runs')).length)
  check('无脚本错误',!errors.length)
} catch(e) {console.log(errors);await snap('failure');throw e}
finally {await browser.close()}
