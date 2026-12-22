// 仅对本地构建和合成接口验证，不访问业务服务或企微。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const WEB = process.env.WEB || 'http://127.0.0.1:17365'
assert.ok(['localhost', '127.0.0.1'].includes(new URL(WEB).hostname))
const out = process.env.OUT || '/tmp/smart-import-review'
fs.mkdirSync(out, { recursive: true })
const file = name => ({ name, mimeType:'text/csv', buffer:Buffer.from('项目名称,项目预算\n合成项目,38000') })
const version = n => String(n).padStart(32,'0')
function batch(id, channel, revision = 1, stage = 'revise') {
  const fields = [{ key:'name', label:'项目名称', type:'text', required:true },
    { key:'owner', label:'项目经理', type:'user', required:true },
    { key:'budget_amount', label:'预算金额', type:'money' },
    { key:'start_date', label:'开工日期', type:'date', required:true },
    { key:'business_line', label:'业务线', type:'business_line', required:true }]
  const done = stage === 'done', edit = stage === 'revise', confirm = stage === 'confirm'
  const sample = (n, owner) => ({_row:n,_issues:owner?[]:['请补充项目经理'],_warnings:[],_status:owner?'ok':'error',
    name:'合成项目 '+n,owner, budget_amount:'38000.00',business_line:'XY', start_date:'2026-12-02',_raw:{budget_amount:'3.8'}})
  const item = {
    id, channel, uploader_id:1, filename:'项目清单-'+id+'.csv', suggestion:{auto_import:true},
    route_name:'项目建档', target_name:'项目台账', status:done?'done':'pending',stage:done?'ready':'confirmation',
    status_name:done?'已导入':'待核对', actions:done?[]:confirm?['confirm_agent','revise_agent']:edit?['revise_agent']:[],
    agent_plan:{version:version(revision),state:done?'completed':'draft',summary:edit?'请补充项目经理。':'核对清洗结果',reason:'按项目名称和日期核对',
      totals:{new:2,knowledge:0,error:edit?1:0,duplicate:0},impacts:[{label:'项目台账'}],
      auto_import:{state:done?'completed':'review',can_confirm:confirm,can_revise:edit||confirm,automatic:done,imported:done?2:0},
      columns:[{col:0,header:'项目名称',field:'name',label:'项目名称'},{col:1,header:'预算',field:'budget_amount',label:'预算金额',unit:'万元'},
               {col:2,header:'负责人',field:revision>1?'owner':null,label:revision>1?'项目经理':null}],
      steps:[{kind:'ledger',target:'project',title:'项目台账',state:done?'executed':'draft',can_import:edit||confirm,
        stats:{total:24,importable:edit?23:24,duplicate:0,error:edit?1:0},source:'本地合成表格',
        fields,editable_fields:fields,preview:[sample(2,'陈某')],review_rows:[sample(25,edit?null:'张某')],preview_truncated:true}]},
  }
  return item
}
const browser = await chromium.launch({channel:'chrome',headless:true})
const ctx = await browser.newContext({locale:'zh-CN',viewport:{width:1360,height:920},reducedMotion:'reduce'})
await ctx.addInitScript(()=>localStorage.setItem('jc_token','synthetic-only'))
const uploads=[], revisions=[], decisions=[], prompts=[], external=[], errors=[]
const records = new Map()
let conflict=false, active=0, allow=true
const tid = 'a'.repeat(32), sid = 'b'.repeat(32)
const task = () => ({ id:tid,session_id:sid,state:'waiting_input',steps:[],message:'请补充并核对。',
  business_results:[{operation_id:'imports.batch',title:'导入批次',result_id:'e'.repeat(32),data:records.get(4),ok:true}] })
await ctx.route('**/*', route=>{
  const req=route.request(), url=new URL(req.url()), endpoint=url.pathname.slice(7)
  const ok=data=>route.fulfill({json:{code:0,data}})
  if(url.origin!==new URL(WEB).origin)return route.abort()
  if(url.pathname==='/health')return ok({mode:'mock'})
  if(!url.pathname.startsWith('/api/'))return route.continue()
  if(endpoint==='/auth/me')return ok({id:1,name:'本地核对',permission_revision:'r1',
    menus:['imports','projects'],buttons:allow?['milestone:write']:[],workbench_enabled:true})
  if(endpoint==='/imports/limits')return ok({agent_available:true,zip_files:100,zip_bytes:50000000})
  if(endpoint==='/imports' && req.method()==='POST'){
    const payload=req.postData()||''
    const smart=payload.includes('name="auto_import"\r\n\r\ntrue')
    uploads.push(smart)
    const row=batch(++active,'web',1,smart?(active===2?'revise':'done'):'blocked')
    if(!smart){row.agent_plan=null;row.suggestion={};row.status='done'}
    if(active===3){
      row.agent_plan.steps[0].title='商机信息表'
      row.agent_plan.steps[0].target='opportunity'
    }
    records.set(active,row)
    return ok({...row,batches:[row]})
  }
  if(endpoint==='/imports'){
    const list=[...records.values()].filter(b=>b.channel!=='xiaoju')
    return ok({items:list,total:list.length,counts:{mine_pending:list.filter(b=>b.status==='pending').length},page_size:20})
  }
  if(endpoint==='/imports/wecom/status')return ok({available:true,identity_verified:true,binding_state:'ready'})
  if(endpoint==='/imports/wecom/sources')return ok([])
  if(endpoint==='/imports/wecom/preview')return ok({id:'c'.repeat(32),state:'ready',kind:'file',title:'企微项目表.csv',kind_name:'微盘文件',row_count:24})
  if(endpoint==='/imports/wecom/confirm'){
    external.push(req.postDataJSON())
    records.set(5,batch(5,'wecom'))
    return ok(records.get(5))
  }
  if(endpoint==='/imports/wecom/batches')return ok({items:[records.get(5)].filter(Boolean)})
  if(endpoint==='/imports/wecom/discover')return ok({items:[]})
  const found=endpoint.match(/^\/imports\/(wecom\/batches\/)?(\d+)(?:\/(revise|decision))?$/)
  if(found){
    const id=Number(found[2]), row=records.get(id)
    if(!found[3])return ok(row)
    const payload=req.postDataJSON()
    if(found[3]==='revise'){
      revisions.push({endpoint,payload})
      if(conflict){
        conflict=false
        return route.fulfill({status:409,json:{code:40901,message:'核对单已更新，请读取最新清单。'}})
      }
      records.set(id,batch(id,row.channel,Number(row.agent_plan.version)+1,payload.mapping?'revise':'confirm'))
    }else{
      decisions.push({endpoint,payload})
      records.set(id,batch(id,row.channel,Number(row.agent_plan.version)+1,'done'))
    }
    return ok(records.get(id))
  }
  if(endpoint==='/assistant/business/files')return ok({id:'f'.repeat(32),filename:'项目表.csv',size:84})
  if(endpoint==='/assistant/catalog')return ok({connectors:[],runtime:{available:true,model:'验收模型'},business_operations:['imports.upload','imports.batch']})
  if(endpoint==='/assistant/sessions')return ok([])
  if(endpoint==='/assistant/tasks' && req.method()==='POST'){
    prompts.push(req.postDataJSON())
    records.set(4,batch(4,'xiaoju'))
    return ok(task())
  }
  if(endpoint==='/assistant/tasks/'+tid)return ok(task())
  if(endpoint==='/assistant/tasks')return ok([])
  return ok({items:[],count:0})
})
const page=await ctx.newPage()
page.on('pageerror',e=>errors.push(e.message))
page.setDefaultTimeout(6800)
const btn=(name,root=page)=>root.getByRole('button',{name,exact:true}).first()
const card=page.locator('.import-decision:visible').last()
const folder=page.locator('.drop input[type=file]').first()
const check=(msg,value)=>{assert.ok(value,msg);console.log('PASS',msg)}
const edit=()=>card.getByLabel('项目经理',{exact:true})
const shot=async name=>{await page.waitForTimeout(360);await page.screenshot({path:out+'/'+name+'.png'})}
const fits=()=>card.evaluate(n=>n.getBoundingClientRect().right<=innerWidth+1&&[...n.querySelectorAll('.decision,.correction,.review-actions')].every(el=>el.clientWidth+1>=el.scrollWidth))
try {
  await page.goto(WEB+'/imports')
  await folder.setInputFiles(file('只核对.csv'))
  await page.getByText('项目清单-1.csv',{exact:true}).first().waitFor()
  check('普通上传不请求自动入账',uploads.join()==='false')
  await page.locator('.import-mode').getByText('智能导入',{exact:true}).click()
  await folder.setInputFiles([file('请核对.csv'),file('不导入.csv')])
  await btn('移除 不导入.csv').click()
  await page.locator('.el-message').first().waitFor({state:'hidden'})
  await shot('select')
  check('智能模式仅列出文件，确认前不发送',uploads.length===1)
  await btn('智能导入 1 份').click()
  await edit().waitFor()
  await shot('edit')
  check('只上传明确选择的资料，越过前 20 行展示待补充项',uploads.join()==='false,true' && !decisions.length &&
    (await card.getByLabel('选择源表行').locator('option:checked').innerText()).includes('第 25 行'))
  await card.locator('summary').first().click()
  await card.getByLabel('原列 负责人').selectOption('owner')
  await btn('重新核对',card).click()
  await edit().waitFor()
  check('列映射修订包含全部原列，不直接写入',revisions.length===1&&!decisions.length&&
    JSON.stringify(revisions[0].payload.mapping)===JSON.stringify({'0':'name','1':'budget_amount','2':'owner'}))
  await edit().fill('张某')
  await card.getByLabel('预算金额',{exact:true}).fill('38001.25')
  await btn('重新核对',card).click()
  await btn('是，按清单导入',card).waitFor()
  const change=revisions.at(-1).payload
  check('只传修改行和业务值，金额按元，确认前无写入',change.version===version(2)&&!decisions.length&&
    change.changes.some(c=>c.row===25&&c.field==='owner'&&c.value==='张某')&&
    change.changes.some(c=>c.field==='budget_amount'&&c.value==='38001.25'))
  await btn('是，按清单导入',card).click()
  await card.waitFor({state:'hidden'})
  check('本人确认仅使用重新校验的新版本',decisions.length===1&&decisions[0].payload.version===version(3))
  await page.locator('.import-mode').getByText('智能导入',{exact:true}).click()
  await folder.setInputFiles(file('已核实商机.csv'))
  await btn('智能导入 1 份').click()
  await page.locator('.queue').getByText(/已自动写入 2 条 · 商机信息表/).waitFor()
  check('已核实资料展示实际入账条数，不再弹窗二次确认',decisions.length===1&&!(await card.count()))
  await page.setViewportSize({width:320,height:780})
  await page.locator('.import-mode').getByText('智能导入',{exact:true}).click()
  await btn('从企业微信导入').click()
  const picker=page.locator('.wecom-picker:visible')
  await picker.getByLabel('企微资料链接').fill('https://doc.weixin.qq.com/doc/test-fixture')
  await btn('读取预览',picker).click()
  await btn('智能导入该快照',picker).click()
  await edit().waitFor()
  check('企微入口明确标记自动导入，手机没有横向溢出',external.at(-1)?.auto_import&&await fits())
  await edit().fill('张某')
  await page.locator('.el-message').first().waitFor({state:'hidden'})
  await shot('mobile')
  conflict=true
  await btn('重新核对',card).click()
  await btn('读取最新清单',card).waitFor()
  check('旧版本冲突保留本人草稿并阻止提交',decisions.length===1&&await edit().inputValue()==='张某'&&
    revisions.at(-1).endpoint==='/imports/wecom/batches/5/revise')
  await btn('读取最新清单',card).click()
  await page.waitForFunction(()=>document.querySelector('.correction input[aria-label="项目经理"]')?.value==='')
  await edit().fill('张某')
  await btn('重新核对',card).click()
  await btn('是，按清单导入',card).click()
  await card.waitFor({state:'hidden'})
  check('企微清单只经本人接口确认',decisions.at(-1).endpoint==='/imports/wecom/batches/5/decision')
  await page.goto(WEB+'/xiaoju')
  await page.locator('input[type=file][accept*=".xlsx"]').last().setInputFiles(file('附件.csv'))
  await btn('核对业务台账').waitFor()
  await btn('智能导入').click()
  check('小聚只填入本人可修改的草稿，未提交无关对话',!prompts.length&&await btn('公司业务').getAttribute('aria-pressed')==='true'&&
    (await page.getByLabel('向小聚描述需求').inputValue()).includes('智能导入附件到业务台账'))
  await btn('发送需求').click()
  await btn('补充资料',page.locator('.smart-receipt')).click()
  await edit().waitFor()
  check('聊天回执能打开同一补充卡片，未自动确认',prompts.length===1&&prompts[0].business_enabled&&decisions.length===2&&await fits())
  allow=false
  await page.goto(WEB+'/xiaoju')
  await page.locator('input[type=file][accept*=".xlsx"]').last().setInputFiles(file('普通.csv'))
  await btn('核对业务台账').waitFor()
  check('没有目标台账写权限保留普通核对，不开放智能导入',!(await btn('智能导入').count()))
  assert.deepEqual(errors,[])
} catch(e) {
  await shot('failure')
  throw e
} finally {await browser.close()}
