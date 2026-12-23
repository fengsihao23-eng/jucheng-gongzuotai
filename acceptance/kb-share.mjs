// Isolated authorization fixtures. No employee data, QR scan or external delivery.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const web=process.env.WEB || 'http://127.0.0.1:17539'
assert(['localhost','127.0.0.1'].includes(new URL(web).hostname))
const out=process.env.OUT || '/tmp/kb-share'
fs.mkdirSync(out,{recursive:true})
const browser=await chromium.launch({channel:'chrome',headless:true})
const context=await browser.newContext({viewport:{width:1360,height:910},locale:'zh-CN'})
await context.addInitScript(()=>localStorage.setItem('jc_token','synthetic-share-qa'))
const doc={id:9001,title:'示例投标方案',version:'v4',revision:'a'.repeat(64),category:'技术方案'}
const me={id:1,name:'示例申请人',dept_name:'运营部',roles:[],menus:['kb','portal'],buttons:[],workbench_enabled:true,permission_revision:'1'}
const form={id:7,version:1,state:'pending',topic:'项目投标方案',purpose:'制作实施计划',assistant:true,requester_name:'示例申请人',requester_department:'运营部',department_code:'js',department_name:'技术部',recipient_name:'资料员',created_at:new Date().toISOString(),expires_at:new Date(Date.now()+86400000).toISOString()}
let row,owner=1,errors=[],requests=[],writes=[],denied=false,revision='1'
const snapshot=()=>({...row,can_review:owner===2&&row.state==='pending',can_read:owner===1&&row.state==='approved',can_cancel:owner===1&&row.state==='pending',can_revoke:owner===2&&row.state==='approved',documents:row.state==='approved'?[doc]:[]})
const endpoint='/kb/sharing'
const sessions='a'.repeat(32)
const secret='只读正文 <b>不解释为 HTML</b>'
const msg={role:'assistant',text:'只读回复 <b>受限摘要</b>',task_id:'t1',shared_read_only:true,links:[{path:'/kb?share=7&doc_shared=9001',label:'查看授权原文'}]}
await context.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await context.route('**/api/v1/**',async route=>{
  const req=route.request(),url=new URL(req.url()),path=url.pathname.slice(7)
  const send=(data=null,code=0)=>route.fulfill({json:{code,data,message:code?'该申请已变化':''}}).catch(()=>{})
  if(path==='/auth/me')return send({...me,id:owner,dept_name:owner===2?'技术部':'运营部',permission_revision:revision})
  if(path==='/kb/meta')return send({departments:[{code:'YY',name:'运营部'}],total_docs:0})
  if(path==='/kb/docs'||path==='/kb/tree'||path==='/kb/categories')return send([])
  if(path==='/assistant/catalog')return send({runtime:{available:true,model:'测试模型'},connectors:[]})
  if(path==='/assistant/sessions/'+sessions) return send(denied?null:{id:sessions,title:'受限',last_task_id:'t1',messages:[{role:'user',text:'请提取要点'},msg]},denied?40301:0)
  if(path==='/assistant/tasks/t1')return send({id:'t1',session_id:sessions,state:'succeeded',message:msg.text,links:msg.links,shared_read_only:true})
  if(path.startsWith('/assistant/')){if(req.method()!=='GET')requests.push(path);return send([])}
  if(path.startsWith('/kb/'))requests.push(path)
  if(path===endpoint&&req.method()==='GET')return send({
    departments:[{code:'js',name:'技术部',contacts:[{name:'资料员',id:2}]}],
    mine:row&&owner===1?[snapshot()]:[],inbox:row&&owner===2?[snapshot()]:[],
  },denied?40301:0)
  if(path===endpoint&&req.method()==='POST'){
    writes.push(req.postDataJSON())
    row={...form,...writes.at(-1)}
    return send(snapshot())
  }
  if(path===endpoint+'/7/choices'){
    const q=url.searchParams.get('q')
    const matches=!q||[doc.title,'投标交付摘要','服务实施排期正文'].some(text=>text.includes(q))
    return send({items:matches?[doc]:[]},owner===2?0:40301)
  }
  if(path===endpoint+'/7/decision'){
    const body=req.postDataJSON()
    writes.push(body)
    if(denied)return send(null,40901)
    row={...row,version:row.version+1,state:{approve:'approved',reject:'rejected',cancel:'cancelled',revoke:'revoked'}[body.action],assistant:body.assistant??row.assistant,note:body.note}
    return send(snapshot())
  }
  if(path===endpoint+'/7/documents/9001')return send({...doc,content_text:secret,expires_at:row.expires_at},denied||!snapshot().can_read?40301:0)
  if(path==='/imports/wecom/status')return send({binding_state:'unbound',available:false})
  return send({items:[],total:0,unread:0})
})
const page=await context.newPage()
page.setDefaultTimeout(5500)
page.on('pageerror',e=>errors.push(e.message))
const drawer=page.locator('.knowledge-share:visible')
const button=(name,root=drawer)=>root.getByRole('button',{name,exact:true})
const ck=(label,value=true)=>{assert(value,label);console.log('PASS',label)}
const see=async text=>drawer.getByText(text,{exact:true}).first().waitFor()
const shot=async name=>page.screenshot({path:out+'/'+name+'.png'})
const visit=async path=>page.goto(web+path)
const fits=async ()=>drawer.evaluate(el=>el.scrollWidth<=el.clientWidth+1&&[...el.querySelectorAll('button,input,textarea,.scroll')].filter(node=>node.getClientRects().length).every(node=>{const r=node.getBoundingClientRect();return r.left>=-1&&r.right<=innerWidth+1}))
const close=async()=>{await button('关闭跨部门资料').click();await drawer.waitFor({state:'hidden'})}
try{
  await visit('/kb')
  await button('跨部门申请',page).click()
  await see('接收部门')
  ck('打开申请不自动拉取其他部门文档',!requests.some(p=>p.includes('/choices'))&&!await drawer.getByText(doc.title).count())
  for(const [label,option] of [['接收部门','技术部'],['接收同事','资料员']]){
    await drawer.locator('.el-select').nth(label==='接收部门'?0:1).click()
    await page.getByRole('option',{name:option,exact:true}).click()
  }
  await drawer.getByLabel('需要的资料').fill(form.topic)
  ck('用途未填写时禁止发送',await button('发送申请').isDisabled())
  await drawer.getByLabel('使用目的').fill(form.purpose)
  await drawer.getByRole('checkbox').check()
  await page.locator('.el-select-dropdown:visible').first().waitFor({state:'hidden'})
  await shot('application')
  await button('发送申请').click()
  await button('撤回申请').waitFor()
  ck('本人明确选择指定同事、主题、用途和小聚范围，提交仅一次',writes.length===1&&writes[0].assistant&&writes[0].department_code==='js'&&writes[0].recipient_id===2)
  await close()
  owner=2
  await visit('/kb?share=7')
  await drawer.getByRole('checkbox',{name:/示例投标方案/}).waitFor()
  ck('通知打开原申请，仅接收人可核对')
  const find=drawer.getByLabel('搜索可授权文档')
  const search=async text=>{
    await find.fill(text)
    await Promise.all([page.waitForResponse(r=>r.url().includes('/choices')&&new URL(r.url()).searchParams.get('q')===text),button('搜索').click()])
  }
  ck('搜索可按标题、摘要和正文核对本部门资料',(await find.getAttribute('placeholder')).includes('标题、摘要或正文'))
  await search('不存在的标题')
  await drawer.getByText(/仅存原件、含敏感信息或待审核/).waitFor()
  ck('空结果说明可授权范围并允许清除搜索',await button('核对授权').isDisabled())
  await shot('empty')
  await button('查看全部可授权资料').click()
  await drawer.getByRole('checkbox',{name:/示例投标方案/}).waitFor()
  ck('清除搜索返回全部可提供文档',(await find.inputValue())==='')
  for(const term of ['投标交付摘要','实施排期']){
    await search(term)
    await drawer.getByRole('checkbox',{name:/示例投标方案/}).waitFor()
  }
  ck('同部门收件人可使用摘要或正文关键词选择已发布资料',writes.length===1)

  await drawer.getByRole('checkbox',{name:/示例投标方案/}).check()
  await drawer.getByRole('checkbox',{name:/允许对方在小聚中查阅/}).check()
  await drawer.getByLabel('授权天数').fill('4')
  await drawer.getByLabel('给同事的回复').fill('请参考部署章节')
  await shot('review')
  await button('核对授权').click()
  ck('核对范围不会直接写入',writes.length===1)
  await button('确认授权').click()
  await button('撤销授权').waitFor()
  ck('确认提交带申请版本、原文版本及有效期',writes.at(-1).documents[0].revision===doc.revision&&writes.at(-1).version===1&&writes.at(-1).days===4&&writes.at(-1).assistant)
  owner=1
  await visit('/kb?share=7&doc_shared=9001')
  await see(secret)
  ck('单独的只读原文不解析 HTML，无下载、编辑入口',!await drawer.locator('.prose b').count()&&!await drawer.getByText(/下载|编辑/).count()&&!requests.some(p=>p.startsWith('/kb/docs/')))
  ck('申请和正文没有写入本地存储',!await page.evaluate(text=>[localStorage,sessionStorage].some(store=>Object.values(store).join('').includes(text)),secret))
  await button('在新对话中问小聚').click()
  await page.waitForURL(u=>u.pathname==='/xiaoju')
  await page.waitForFunction(()=>document.querySelector('textarea')?.value.includes('知识文档 #9001'))
  ck('问小聚只准备草稿，无自动发送，关闭联网并开启公司业务',!requests.includes('/assistant/tasks')&&await button('公司业务',page).getAttribute('aria-pressed')==='true'&&await button('联网搜索',page).getAttribute('aria-pressed')==='false')
  await visit('/xiaoju/'+sessions)
  await page.getByText(msg.text,{exact:true}).waitFor()
  ck('受限会话没有导出、复制或生成按钮',!await page.getByRole('button',{name:/导出回复|复制回复/}).count()&&!await page.locator('.shared-text b').count())
  ck('授权对话锁定公司业务并关闭联网和附件',await button('公司业务',page).isDisabled()&&await button('联网搜索',page).isDisabled()&&await button('添加文件',page).isDisabled())
  denied=true
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await page.getByText(/已隐藏跨部门回复/).waitFor()
  ck('受限会话重新核验失败时清空须授权的原文链接和回复',!await page.getByText(msg.text).count()&&!await page.getByText('查看授权原文').count())
  denied=false
  await page.setViewportSize({width:320,height:770})
  await button('跨部门申请',page).click()
  await button('我的申请').click()
  await drawer.locator('.item').first().click()
  await button('阅读').waitFor()
  await shot('mobile')
  ck('320px 手机跨部门资料卡无横向溢出',await fits())
  ck('320px 小聚顶栏无横向溢出',await page.locator('.top').first().evaluate(e=>e.scrollWidth<=e.clientWidth+1))
  await button('阅读').click()
  await see(secret)
  denied=true
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await drawer.getByText(/申请或权限已变化/).waitFor()
  ck('授权变化后立即移除正文',!await drawer.getByText(secret).count())
  denied=false
  owner=2
  await visit('/kb?share=7')
  await button('撤销授权').click()
  await button('确认撤销授权').click()
  await see('已撤销')
  ck('原接收人可以撤销授权',writes.at(-1).action==='revoke')
  owner=1
  const readCount=()=>requests.filter(p=>p.endsWith('documents/9001')).length
  const n=readCount()
  await visit('/kb?share=7&doc_shared=9001')
  await drawer.getByText(/未获授权或已失效/).waitFor()
  ck('旧链接无法重放读取',readCount()===n)
  owner=2
  row={...form}
  await visit('/kb?share=7')
  await drawer.getByRole('checkbox',{name:/示例投标方案/}).waitFor()
  await drawer.getByRole('checkbox',{name:/示例投标方案/}).check()
  await button('核对授权').click()
  await button('确认授权').click()
  await button('撤销授权').waitFor()
  ck('只授予本人阅读，无需同时授权小聚',writes.at(-1).assistant===false)
  owner=1
  await visit('/kb?share=7')
  await button('阅读').waitFor()
  ck('本人阅读权限无问小聚入口',!await button('问小聚').count())
  await button('阅读').click()
  await see(secret)
  owner=3
  revision='2'
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await drawer.waitFor({state:'hidden'})
  ck('换号后不保留旧正文',!await page.getByText(secret).count())
  owner=2
  row={...form}
  await visit('/kb?share=7')
  await button('拒绝').click()
  await drawer.getByLabel('给同事的回复').fill('请先核对资料用途')
  await button('确认拒绝').click()
  await see('未通过')
  ck('拒绝申请不附带文档',writes.at(-1).action==='reject'&&!writes.at(-1).documents)
  owner=1
  row={...form}
  await visit('/kb?share=7')
  await button('撤回申请').click()
  await button('确认撤回申请').click()
  await see('已撤回')
  ck('发起人可在对方处理前撤回',writes.at(-1).action==='cancel')
  row={...form}
  owner=2
  await visit('/kb?share=7')
  await drawer.getByRole('checkbox',{name:/示例投标方案/}).check()
  await button('核对授权').click()
  denied=true
  await button('确认授权').click()
  await drawer.getByText(/申请或权限已变化/).waitFor()
  ck('原件版本发生变化后失效，不能提交旧清单',!await button('确认授权').count())
  ck('无前端脚本异常',errors.length===0)
}catch(e){console.error(errors);await shot('failure');throw e}finally{await browser.close()}
