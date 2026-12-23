// Synthetic responses only. No employee attachments or network access.
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const web = process.env.WEB || 'http://127.0.0.1:15347'
assert.ok(['localhost','127.0.0.1'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/kb-upload'
fs.mkdirSync(out, { recursive:true })
const browser = await chromium.launch({ channel:'chrome',headless:true })
const ctx = await browser.newContext({ viewport: { width:1300, height:900 }, locale:'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token','synthetic'))
const errors = [], writes = []
let mode = 'timeout', review = false, slow
await ctx.route('**/health',r=>r.fulfill({json:{mode:'mock',status:'ok'}}))
await ctx.route('**/api/v1/**',async route=>{
  const req=route.request(), path=new URL(req.url()).pathname.slice(7)
  const ok = data=>route.fulfill({json:{code:0,data}})
  const fail = message=>route.fulfill({status:400,json:{code:40001,message}})
  if(path==='/auth/me')return ok({id:501,name:'本地验收',menus:['kb'],roles:[],buttons:[],dept_name:'项目部'})
  if(path==='/kb/meta')return ok({total_docs:0,can_manage:false,my_uploads:0,departments:[{code:'OPS',name:'项目部'}],import_review_enabled:review})
  if(path==='/kb/tree')return ok([{id:1,name:'方案模板',children:[{id:2,name:'投标文件'}]}])
  if(path==='/kb/docs' && req.method()==='GET')return ok([])
  if(path==='/kb/docs' && req.method()==='POST'){
    writes.push(req.postDataBuffer().includes(Buffer.from('name="visible_depts"\r\n\r\nOPS')))
    return ok({id:20,access_limited:true,status:review?'pending':'published'})
  }
  if(path==='/kb/suggest'){
    if(mode==='slow'){slow=route; return}
    if(mode==='timeout')return fail('请求超时，请稍后重试')
    if(mode==='protected')return fail('检测到可能含员工个人信息的档案，请在人事模块处理，不能作为共享知识提交。')
    return ok({source:'rule',title:'合成投标书',preview:'设备安装与实施方案',chars:5000,category:'方案模板',subcategory:'投标文件',tags:['投标']})
  }
  return ok({items:[],count:0})
})
const page=await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror',e=>errors.push(e.message))
const pass=(label,value)=>{assert.ok(value,label);console.log('PASS',label)}
const button=(name,base=page)=>base.getByRole('button',{name,exact:true})
const dlg=page.locator('.el-dialog:visible').filter({hasText:'上传文档到知识库'})
const select=async name=>dlg.locator('input[type=file]').setInputFiles({name,mimeType:'application/vnd.openxmlformats-officedocument.wordprocessingml.document',buffer:Buffer.alloc(6815744)})
try{
  await page.goto(web+'/kb')
  await button('上传文档').click()
  await dlg.getByRole('switch',{ name:'AI 智能整理' }).click()
  await select('示例公司投标文件.docx')
  await button('重新读取',dlg).waitFor()
  pass('读取超时保留原文件、禁止空提交', (await dlg.innerText()).includes('6.5 MB') && await button('提交',dlg).isDisabled())
  pass('读取失败仅展示一处可恢复提示',await dlg.locator('[role=alert]').count()===1 && !await page.locator('.el-message--error').count())
  await page.screenshot({path:out+'/retry.png'})
  mode='ok'
  await button('重新读取',dlg).click()
  await dlg.locator('.kbf').waitFor()
  pass('重试成功并正确显示免审核状态',(await dlg.innerText()).includes('提交后直接发布')&&!/审核/.test(await dlg.innerText()))
  await button('提交',dlg).click()
  await dlg.waitFor({state:'hidden'})
  pass('提交保留原部门、只发送一次',writes.length===1 && writes[0])
  mode='protected'
  await button('上传文档').click()
  await dlg.getByRole('switch',{ name:'AI 智能整理' }).click()
  await select('投标附件.docx')
  await dlg.getByText(/脱敏/).waitFor()
  pass('敏感资料不可提交或跳过预读',await button('提交',dlg).isDisabled()&&!await button('重新读取',dlg).count()&&writes.length===1)
  await button('移除 投标附件.docx',dlg).click()
  mode='slow'
  const started=page.waitForRequest(r=>r.url().endsWith('/kb/suggest'))
  await select('旧附件.docx')
  await started
  await button('移除 旧附件.docx',dlg).click()
  mode='ok'
  await select('新附件.docx')
  await dlg.locator('.kbf').waitFor()
  if (slow) await slow.fulfill({status:400,json:{code:40001,message:'旧文件读取失败'}}).catch(()=>{})
  pass('移除时取消旧请求，迟到错误不覆盖新文件',!(await page.innerText('body')).includes('旧文件读取失败') && !await dlg.locator('.upload-problem').count())
  review=true
  await page.reload()
  await page.setViewportSize({width:320,height:740})
  await button('上传文档').click()
  await dlg.getByRole('switch',{ name:'AI 智能整理' }).click()
  await select('投标文件.docx')
  await dlg.locator('.kbf').waitFor()
  pass('审核开启时保留原有分类审核提示',(await dlg.innerText()).includes('需该分类审核人审核'))
  pass('窄屏没有横向溢出',await dlg.evaluate(d=>d.scrollWidth<=d.clientWidth+1))
  await page.screenshot({path:out+'/mobile.png'})
  pass('无脚本错误',errors.length===0)
}finally{await browser.close()}
