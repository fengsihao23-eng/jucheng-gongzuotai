// 完全隔离的合成多账号测试。所有接口仅在本机窗口生成响应。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'
const WEB=process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(WEB).hostname))
const OUT=process.env.OUT || '/tmp/organizer'
fs.mkdirSync(OUT,{recursive:true})
const browser=await chromium.launch({channel:'chrome',headless:true})
const context=await browser.newContext({viewport:{width:1366,height:910},locale:'zh-CN'})
await context.addInitScript(()=>localStorage.setItem('jc_token','synthetic-organizer'))
const modules=[{key:'account',label:'个人中心'},{key:'hr',label:'人事中心'},{key:'xiaoju',label:'小聚'},{key:'notifications',label:'消息通知'},{key:'admin',label:'无权模块'}]
const make=(n,props={})=>({
  id:String(n).padStart(64,'0'), version:String(n).padStart(64,'1'), module:'account',label:'个人中心',kind:'报销关联',
  state:'pending',title:'差旅明细 '+n,reason:'申请单号与两笔记录相同，请核对费用明细。',native:false,reviewer:true,automatic:false,
  path:'/account',targets:[{id:'a'.repeat(64),label:'交通费 · 巡检出行',path:'/notifications'},
    {id:'b'.repeat(64),label:'住宿费 · 驻点服务',path:'/account'},
    {id:'c'.repeat(64),label:'无权查看的目标',path:'/admin'},{id:'d'.repeat(64),label:'无效外链',path:'https://example.com/path'}],
  ...props,
})
const items=[
  make(1),make(2,{title:'审批记录',native:true,path:'/notifications'}),
  make(3,{state:'linked',selected:'a'.repeat(64),automatic:true,title:'已归类的回执'}),
  make(4,{state:'linked',selected:'a'.repeat(64),reviewer:false,title:'部门共享的回执'}),
  make(5,{module:'hr',label:'人事中心',kind:'原单核对',title:'车辆资料待补全',path:'/hr?tab=vehicles&review='+'b'.repeat(64),native:true}),
  make(6,{module:'hr',label:'人事中心',title:'不可见考勤数据',path:'/hr?tab=attendance'}),
  make(7,{module:'xiaoju',label:'小聚',title:'现有待确认单',path:'/xiaoju',native:true}),
  make(8,{module:'notifications',label:'消息通知',title:'待关联通知',path:'/notifications'}),
]
const requests=[], posted=[], errors=[]
let many=false,allowSources=true,sourceReads=0,owner=1, revision=1, fail=0, denied=false, slow=false
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms))
await context.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await context.route('**/api/v1/**',async r=>{
  const req=r.request(), url=new URL(req.url()), path=url.pathname.slice(7)
  const ok=data=>r.fulfill({json:{code:0,data}}).catch(()=>{})
  if(path==='/auth/me')return ok({id:owner,name:'演练人员'+owner,dept_name:'示例部门',buttons:denied?[]:allowSources?['hr:write','receivables:source']:['hr:write'],roles:[],data_scope:'all',menus:denied?[]:['hr','receivables'],workbench_enabled:true,
    sections:{hr:['vehicles']},permission_revision:String(revision)})
  if(path==='/imports/wecom/status')return ok({available:false,binding_state:'unbound'})
  if(path==='/hr/vehicles')return ok({can_write:true,can_match:true,vehicles:[],keepers:[],start:'2026-12-01',end:'2026-12-31',monthly:[],by_vehicle:[],events:[],alerts:[],totals:{},approvals:[],sync:{enabled:true,source_count:2}})
  if(path==='/hr/vehicles/intake')return ok({unresolved:2,groups:['a','b'].map(letter=>({key:letter,version:letter.repeat(64),title:'订单 '+letter,kind:'unknown',reason:'目标核对组 '+letter,sources:[]}))})
  if(path==='/finance-ledgers/schema')return ok({ledgers:{}})
  if(path.startsWith('/receivables/sources'))sourceReads++
  if(path==='/assistant/catalog')return ok({connectors:[],runtime:{available:true,model:'模拟模型'}})
  if(path.startsWith('/assistant/'))return ok([])
  if(path==='/organizer') {
    const scope=url.searchParams.get('module')||'', state=url.searchParams.get('state'), q=url.searchParams.get('q')
    const page=Number(url.searchParams.get('page')),size=Number(url.searchParams.get('size'))
    requests.push({scope,state,q,owner,page,size})
    const data=many ? Array.from({length:221},(_,i)=>make(1000+i,{title:'资料来源'+(1000+i)+'长标题'.repeat(12),targets:[{id:'8'.repeat(64),label:'工单'+('6'.repeat(82)),path:'/account'}]})) : owner===1 ? items : [make(9,{title:'新账号自己的待办'})]
    const filtered=data.filter(item=>(!scope||scope===item.module)&&(!q||item.title.includes(q)))
    const counts=Object.fromEntries(['pending','linked','ignored'].map(s=>[s,filtered.filter(it=>it.state===s).length]))
    const list=filtered.filter(item=>item.state===state)
    const snapshot=JSON.parse(JSON.stringify({items:list.slice((page-1)*size,page*size),modules,total:list.length,counts}))
    if(slow && owner===1){slow=false;await wait(600)}
    return ok(snapshot)
  }
  if(path==='/organizer/run' || path==='/organizer/decisions') {
    const body=req.postDataJSON()
    posted.push({path,body})
    if(fail) {
      const code=fail;fail=0
      return r.fulfill({json:{code,message:code===40301?'授权失效':'本次保存失败'}})
    }
    if(path==='/organizer/run')return ok({linked:2})
    const row=items.find(item=>item.id===body.id)
    row.state={link:'linked',ignore:'ignored',reopen:'pending'}[body.action]
    row.automatic=false
    row.selected=body.target_id||null
    row.version=String(100+posted.length).padStart(64,'5')
    return ok({state:row.state})
  }
  return ok({items:[],total:0,unread:0})
})
const page=await context.newPage()
page.setDefaultTimeout(6500)
page.on('pageerror',e=>errors.push(e.message))
const button=(name,root=page)=>root.getByRole('button',{name,exact:true})
const drawer=page.locator('.organizer-drawer:visible')
const card=page.locator('.organizer-hint')
const open=()=>button('小聚整理',page.locator('.top')).click()
const close=async()=>{await button('关闭小聚整理',drawer).click();await drawer.waitFor({state:'hidden'})}
const tab=name=>drawer.locator('nav button').filter({hasText:name}).click()
const article=name=>drawer.locator('.item').filter({hasText:name})
const assertUI=(name,condition)=>{assert.ok(condition,name);console.log('PASS',name)}
const snap=async name=>{await wait(390);await page.screenshot({path:OUT+'/'+name+'.png'})}
const refresh=async()=>{revision++;await page.evaluate(()=>window.dispatchEvent(new Event('focus')))}
const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1&&[...document.querySelectorAll('.organizer-drawer,.organizer-hint,header.top,.organizer .item,.organizer .option,.organizer .decisions')].every(n=>n.scrollWidth<=n.clientWidth+1))
try{
  await page.goto(WEB+'/account')
  await card.waitFor()
  assertUI('首次只读当前模块，提示本人事项且不抢焦点',requests.length===1&&requests[0].scope==='account'&&!await drawer.count()&&!posted.length)
  await snap('entry')
  await card.locator('.prompt').click()
  const first=article('差旅明细 1')
  await first.getByText('交通费 · 巡检出行').waitFor()
  assertUI('依据和候选均可核对，未授权目标及外部地址不可见',!(await drawer.innerText()).match(/无权查看的目标|无效外链/) && !(await drawer.locator('input:checked').count()))
  await snap('drawer')
  await first.getByLabel('交通费 · 巡检出行',{exact:true}).check()
  fail=40901
  await button('确认关联',first).click()
  await first.getByRole('alert').waitFor()
  assertUI('失败保留候选草稿',await first.getByLabel('交通费 · 巡检出行',{exact:true}).isChecked())
  await button('确认关联',first).click()
  await first.waitFor({state:'detached'})
  assertUI('关联使用源版本和明确选择的目标',posted.at(-1).body.version==='1'.repeat(64)&&posted.at(-1).body.target_id==='a'.repeat(64))
  const native=article('审批记录')
  await button('前往原模块核对',native).waitFor()
  assertUI('原生审核单只提供跳转，不能直接确认关联',!await button('确认关联',native).count()&&!await button('不关联',native).count())
  await tab('已关联')
  const manual=article('差旅明细 1')
  await manual.locator('.summary').click()
  await button('重新选择',manual).click()
  await manual.getByLabel('住宿费 · 驻点服务',{exact:true}).check()
  await button('确认关联',manual).click()
  await button('重新选择',manual).waitFor()
  await button('撤回决定',manual).click()
  await button('确认撤回',manual).click()
  await manual.waitFor({state:'detached'})
  assertUI('已确认记录可重选并撤回',posted.at(-2).body.target_id==='b'.repeat(64)&&posted.at(-1).body.action==='reopen')
  const readonly=article('部门共享的回执')
  await readonly.locator('.summary').click()
  assertUI('只读条目不提供审核按钮',!(await readonly.innerText()).match(/撤回决定|重新选择|不关联/))
  const automatic=article('已归类的回执')
  await automatic.locator('.summary').click()
  assertUI('自动关联与人工决定区分，自动项不提供撤回人工决定',!await button('撤回决定',automatic).count()&&await button('重新选择',automatic).isVisible())
  await button('不关联',automatic).click()
  await button('确认不关联',automatic).click()
  await automatic.waitFor({state:'detached'})
  await tab('不关联')
  await automatic.locator('.summary').click()
  assertUI('不关联有二次确认且保留撤销入口',posted.at(-1).body.action==='ignore'&&await button('撤回决定',automatic).count()===1)
  await tab('待核对')
  await button('整理本模块',drawer).click()
  await drawer.getByText(/本次新增自动关联/).waitFor()
  assertUI('整理本页不会请求全局',posted.at(-1).body.module==='account' && requests.every(r=>r.scope==='account'))
  await button('全部模块',drawer).click()
  await article('车辆资料待补全').waitFor()
  assertUI('主动打开全局才查询全部，并按分区隐藏无权限原单',requests.at(-1).scope===''&&!await article('不可见考勤数据').count())
  await button('整理全部模块',drawer).click()
  await drawer.getByText(/本次新增自动关联/).waitFor()
  assertUI('主动整理全部使用全局参数且不冒充当前页面',posted.at(-1).body.module==='')
  await drawer.locator('.el-select').click()
  assertUI('模块筛选不展示未开通模块',!await page.getByRole('option',{name:'无权模块'}).count())
  await page.getByRole('option',{name:'人事中心',exact:true}).click()
  await article('车辆资料待补全').waitFor()
  assertUI('按模块精确筛选',requests.at(-1).scope==='hr'&&await drawer.locator('.item').count()===1)
  await drawer.getByLabel('搜索整理清单').fill('空查询')
  await drawer.getByText('没有找到匹配的内容').waitFor()
  assertUI('关键词精确传递，空态可恢复',requests.at(-1).q==='空查询')
  await close()
  await card.waitFor()
  await button('稍后处理本页提醒').click()
  await page.reload()
  await card.waitFor()
  assertUI('同账号稍后处理不重复提示同版本，浏览器不缓存标题',!(await card.innerText()).includes('差旅明细 1')&&!await page.evaluate(()=>JSON.stringify(sessionStorage).includes('差旅明细')))
  await page.setViewportSize({width:320,height:764})
  const deepStart=requests.length
  await page.goto(WEB+'/account?organize=1')
  await article('车辆资料待补全').waitFor()
  await snap('mobile')
  assertUI('深链直接打开本人全部待核对，窄屏布局无横向溢出',await button('全部模块',drawer).getAttribute('aria-pressed')==='true'&&await fits())
  assertUI('全局直达仅查询一次，不重复加载本页和全量清单',requests.length===deepStart+1&&requests.at(-1).scope==='')
  many=true
  await button('刷新整理清单',drawer).click()
  await drawer.getByText(/^资料来源1000/).waitFor()
  assertUI('320px 宽下长标题、长编号和三位计数正常换行',await fits()&&await drawer.locator('.item').count()===20)
  await drawer.locator('.btn-next').click()
  await drawer.getByText(/^资料来源1020/).waitFor()
  assertUI('按页查询，翻页后不残留上页项目',requests.at(-1).page===2&&requests.at(-1).size===20&&!await drawer.getByText(/^资料来源1000/).count())
  many=false
  await button('刷新整理清单',drawer).click()
  await article('车辆资料待补全').waitFor()
  assertUI('数据总量缩小时自动回到有效页',requests.at(-1).page===1)
  const fleet=article('车辆资料待补全')
  await fleet.locator('.summary').click()
  await button('前往原模块核对',fleet).click()
  const intake=page.locator('.intake-dialog:visible')
  await intake.getByText('目标核对组 b').waitFor()
  await page.waitForURL(url=>url.pathname==='/hr' && !url.searchParams.has('review'))
  assertUI('车辆原单直达指定版本核对组，保留业务按钮且不重叠',await button('小聚整理中心').count()===1&&await button('小聚整理').count()===1)
  await button('稍后处理',intake).click()
  await page.goto(WEB+'/hr?tab=vehicles&review='+'c'.repeat(64))
  await page.getByText(/该组资料已有变化/).waitFor()
  assertUI('车辆链接失效不打开其它单据',!await intake.count())
  await page.setViewportSize({width:1160,height:820})
  await page.goto(WEB+'/receivables?tab=sources')
  await page.getByText('先核对源行',{exact:false}).waitFor()
  assertUI('真实账表路由进入来源核对',sourceReads>0&&await page.getByRole('tab',{name:'来源核对'}).getAttribute('aria-selected')==='true')
  sourceReads=0
  allowSources=false
  await page.reload()
  await page.getByText('开票清单').waitFor()
  assertUI('缺来源授权时不访问来源接口',sourceReads===0&&await page.getByRole('tab',{name:'来源核对'}).count()===0)
  await page.setViewportSize({width:320,height:764})
  await page.goto(WEB+'/account?organize=1')
  await article('车辆资料待补全').waitFor()
  slow=true
  await button('刷新整理清单',drawer).click()
  owner=2
  denied=true
  await refresh()
  await card.getByText('新账号自己的待办').waitFor({state:'attached'})
  await wait(720)
  assertUI('切换账号后旧请求不回填数据',!(await page.locator('body').innerText()).match(/差旅明细|车辆资料|审批记录/))
  if(!await drawer.count())await open()
  const own=article('新账号自己的待办')
  await own.getByLabel('交通费 · 巡检出行',{exact:true}).check()
  fail=40301
  await button('确认关联',own).click()
  await drawer.getByRole('alert').waitFor()
  assertUI('权限拒绝时清空明细、已选目标和草稿',!await drawer.locator('.item,.option').count())
  await close()
  await page.goto(WEB+'/xiaoju')
  await button('小聚整理',page.locator('.top')).waitFor()
  assertUI('独立小聚页面同样可查看整理',await fits())
  assertUI('无脚本错误',!errors.length)
}catch(e){console.error(errors);await snap('failure');throw e}
finally{await browser.close()}
