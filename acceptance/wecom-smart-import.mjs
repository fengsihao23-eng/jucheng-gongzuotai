// 仅本机模拟企微资料发现与导入，不使用真实授权、审批或业务数据。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const WEB = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(WEB).hostname))
const OUT = process.env.OUT || '/tmp/wecom-smart-import'
fs.mkdirSync(OUT,{recursive:true})
const browser = await chromium.launch({channel:'chrome',headless:true})
const ctx=await browser.newContext({viewport:{width:1280,height:865}, locale:'zh-CN'})
await ctx.addInitScript(()=>localStorage.setItem('jc_token','only-local-account'))
let user=1, revision=1, verified=false, failDiscover=false, approve=false, checks=0
const posts=[], decisions=[], requests=[], errors=[], records=[], snapshots=[]
const source=(id,title,state='selection')=>({id:String(id).padStart(32,'0'),kind_name:'微盘文件',title,state})
const receipt=(id,stage)=>({
  id, filename:'资料'+id+'.xlsx',uploader_id:user,channel:'wecom',suggestion:{auto_import:true},
  status:stage==='completed'?'done':stage==='processing'?'processing':'pending',
  status_name:stage==='blocked'?'缺少业务权限':'待核对',actions:stage==='review'?['confirm_agent']:stage==='blocked'?['analyze_agent']:[],
  agent_plan: {version:'v1',summary:'项目清单',reason:'核对映射',impacts:[{label:'项目台账'}],warnings:[],
    totals:{new:2,knowledge:0,duplicate:0,error:0},steps:[],state:stage==='completed'?'completed':stage==='processing'?'executing':'draft',
    auto_import:{state:stage==='blocked'?'review':stage,can_confirm:stage==='review',imported:stage==='completed'?2:0,reason:stage==='blocked'?'缺少目标模块写入权限':'请核对字段'}},
})
await ctx.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await ctx.route('**/api/v1/**',async r=>{
  const req=r.request(),url=new URL(req.url()),path=url.pathname.slice(7)
  requests.push(path)
  const ok=data=>r.fulfill({json:{code:0,data}}).catch(()=>{})
  if(path==='/auth/me')return ok({id:user,name:'基础账号'+user,menus:[],buttons:[],roles:[],starter_access:true,workbench_enabled:true,permission_revision:String(revision)})
  if(path==='/imports/wecom/status')return ok({available:verified,identity_verified:verified,binding_state:verified?'ready':'unbound'})
  if(path==='/wecom-personal/bind')return ok({session_id:'test',state:'pending',expires_at:Math.floor(Date.now()/1000)+60})
  if(path.endsWith('/test/qr')) return r.fulfill({contentType:'image/png',body:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWaUAAAAASUVORK5CYII=','base64')})
  if(path.endsWith('/bind/test')) {verified=true;return ok({state:'ready',binding_state:'ready',identity_verified:true})}
  if(path==='/imports/wecom/discover'){
    if(failDiscover)return r.fulfill({json:{code:50201,message:'最近资料不可用'}})
    if(url.searchParams.get('cursor'))return ok({items:[source(3,'会议纪要.docx')],has_more:false})
    return ok({items:[source(1,'项目费用明细.xlsx'),source(2,'客户信息表.xlsx')],has_more:true,next_cursor:'next'})
  }
  if(path==='/imports/wecom/search')return ok({items:[source(4,'权限测试.xlsx')],has_more:false})
  if(path==='/imports/wecom/sources')return ok(snapshots)
  if(path==='/imports/wecom/preview'){
    const body=req.postDataJSON()
    const n=Number(body.source_id)
    const item=source(n+10,'预览资料'+n+'.xlsx',n===2?'reading':'ready')
    snapshots.push(item)
    return ok(item)
  }
  if(path.startsWith('/imports/wecom/sources/')) {
    const item=snapshots.find(x=>x.id===path.split('/').at(-1))
    item.state='ready'
    return ok(item)
  }
  if(path==='/imports/wecom/confirm') {
    const body=req.postDataJSON()
    posts.push(body)
    const id=Number(body.source_id)
    const batch=receipt(id,id===11?'completed':id===12?'processing':'blocked')
    records.push(batch)
    snapshots.find(s=>s.id===body.source_id).state='imported'
    return ok(batch)
  }
  if(path==='/imports/wecom/batches'){
    checks++
    if(checks>1 && !approve)for(const [i,item] of records.entries())if(item.id===12)records[i]=receipt(12,'review')
    return ok({items:[...records,{...receipt(88,'completed'),uploader_id:99,filename:'错误账号记录'}]})
  }
  if(path==='/imports/wecom/batches/14/retry') {
    const fresh=receipt(14,'review')
    fresh.agent_plan.steps=[{kind:'knowledge',title:'资料14',category:'业务资料',visibility:'private',will_publish:false,summary:'需要审核'}]
    Object.assign(fresh.agent_plan.auto_import,{destination:'knowledge',will_publish:false})
    records[records.findIndex(b=>b.id===14)] = fresh
    return ok(fresh)
  }
  if(path==='/imports/wecom/batches/14')return ok(records.find(b=>b.id===14))
  if(path==='/imports/wecom/batches/12')return ok(records.find(b=>b.id===12))
  if(path==='/imports/wecom/batches/12/decision'){
    decisions.push(req.postDataJSON())
    approve=true
    records[records.findIndex(b=>b.id===12)]=receipt(12,'completed')
    return ok(receipt(12,'completed'))
  }
  return ok({items:[],count:0})
})
const page=await ctx.newPage()
page.setDefaultTimeout(8500)
page.on('pageerror',e=>errors.push(e.message))
const dialog=page.locator('.wecom-picker:visible')
const button=(name,root=page)=>root.getByRole('button',{name,exact:true})
const open=()=>button('企微同步',page.locator('.top')).click()
const snap=async name=>{await page.waitForTimeout(400);await page.screenshot({path:OUT+'/'+name+'.png'})}
const check=(name,ok)=>{assert.ok(ok,name);console.log('PASS',name)}
try {
  await page.goto(WEB+'/account')
  await open()
  await dialog.getByAltText('用本人企业微信扫描授权').waitFor()
  check('未核实本人身份之前没有发现或读取入口', !requests.includes('/imports/wecom/discover'))
  await dialog.getByLabel('选择 项目费用明细.xlsx').waitFor()
  check('无导入菜单账号可查看本人候选，未自动提交',!posts.length&&!requests.includes('/imports'))
  await button('加载更多',dialog).click()
  await dialog.getByLabel('选择 会议纪要.docx').waitFor()
  await dialog.getByLabel('选择 项目费用明细.xlsx').check()
  await dialog.getByLabel('选择 客户信息表.xlsx').check()
  await snap('selection')
  check('先勾选并明确告知写入后果', posts.length===0 && (await dialog.innerText()).includes('直接写入'))
  await button('智能导入',dialog).click()
  await page.locator('.sync-tray').getByText('已完成',{exact:true}).first().waitFor()
  await dialog.waitFor({state:'hidden'})
  check('只自动处理明确选择且已读取的资料',posts.length===2 && posts.every(p=>p.auto_import===true&&p.intelligent===true) && posts.map(p=>Number(p.source_id)).sort().join() === '11,12')
  const confirm=page.locator('.personal-decision:visible')
  await button('是，按清单导入',confirm).waitFor()
  await snap('review')
  check('只有待核对项目弹窗，未替用户批准',decisions.length===0&&requests.includes('/imports/wecom/batches/12')&&!requests.includes('/imports/wecom/batches/11'))
  await button('是，按清单导入',confirm).click()
  await confirm.waitFor({state:'hidden'})
  check('复核使用原版本和本人的专用接口', decisions.length===1&&decisions[0].approve===true&&decisions[0].version==='v1')
  check('回执不显示其他账号内容', !await page.getByText('错误账号记录').count())
  await page.setViewportSize({width:320,height:844})
  failDiscover=true
  await open()
  await button('重试获取',dialog).waitFor()
  await dialog.getByLabel('企微资料关键词').fill('权限')
  await button('搜索',dialog).click()
  await dialog.getByLabel('选择 权限测试.xlsx').waitFor()
  await snap('phone')
  check('最近列表失败时仍可搜索且手机不溢出', await dialog.evaluate(node=>node.getBoundingClientRect().right<=innerWidth+1&&node.scrollWidth<=node.clientWidth+1))
  await dialog.getByLabel('选择 权限测试.xlsx').check()
  await button('智能导入',dialog).click()
  await dialog.waitFor({state:'hidden'})
  check('无业务权限无确认入口', !await button('核对清单').count() && !await confirm.count() && decisions.length===1)
  await snap('receipts')
  await button('关闭同步进度').click()
  await page.locator('.sync-tray').waitFor({state:'hidden'})
  await open()
  await button('查看我的导入记录',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await button('重新整理').click()
  await button('确认保存并送审',confirm).waitFor()
  check('关闭后可重新打开个人记录，重试只生成新核对单，个人知识保存前需本人确认', decisions.length===1 && requests.includes('/imports/wecom/batches/14/retry') &&
    (await confirm.innerText()).includes('平台授权管理人员可按权限查看'))
  await snap('phone-knowledge')
  user=2;revision++
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await page.locator('.sync-tray').waitFor({state:'detached'})
  check('换账号移除旧回执',!await page.locator('.sync-tray').count())
  check('浏览器无未处理异常',!errors.length)
} catch(e) { console.log(errors);await snap('failure');throw e }
finally {await browser.close()}
