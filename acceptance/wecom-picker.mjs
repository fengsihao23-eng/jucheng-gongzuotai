// 仅本机合成状态，不连接真实企业微信，不扫描二维码。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'
const web = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1','localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/wecom-picker'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel:'chrome', headless:true })
const ctx = await browser.newContext({ viewport: { width: 1290, height: 895 }, locale:'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token','synthetic-ui-only'))
const prompts = [], attachments = [], confirms = [], errors = [], requests = []
const sid = 'd'.repeat(32), tid = 'e'.repeat(32)
let state = 'unbound', phase = 'pending', user = 1, revision = 1, ticket = 0, sequence = 0, sources = [], expireSearch = false, retryStatus = false
const task = { id:tid, session_id:sid, message:'材料已核对', state:'succeeded',steps:[] }
function row(title, status='ready', url='') {
  return { id:String(++sequence).padStart(32,'0'), title, kind_name:'文档', state:status, url,
    preview_text:'样例内容', row_count:null, page_count:1, tables:[{ id:'TAB',name:'员工资料',rows:2 }] }
}
const profile = () => ({ id:user, name:'验收账号' + user, roles:[], data_scope:'dept', permission_revision:'v' + revision, workbench_enabled:true, starter_access:true,
  menus: user === 1 ? ['imports','hr'] : ['hr'], sections:{hr:['employees']}, buttons:['hr:write'] })
const qr = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWaUAAAAASUVORK5CYII=','base64')
await ctx.route('**/health', r => r.fulfill({json:{status:'ok', mode:'mock'}}))
await ctx.route('**/api/v1/**', async r => {
  const request = r.request()
  const url = new URL(request.url()), path = url.pathname.slice(7), method = request.method()
  requests.push({path, method})
  const reply = (data, code=0, message='ok') => r.fulfill({ json:{code,message,data} }).catch(()=>{})
  if (path === '/auth/me') return reply(profile())
  if (path === '/imports') return reply({ items:[], total:0, page_size:20, counts:{} })
  if (path === '/hr/employees' || path === '/assistant/sessions') return reply([])
  if (path === '/assistant/sessions/'+sid) return reply({id:sid,last_task_id:tid,messages:[{ role:'user',text:'上一轮' }, {role:'assistant',text:task.message,task_id:tid}]})
  if (path === '/assistant/tasks/'+tid) return reply(task)
  if (path === '/assistant/catalog') return reply({connectors:[], runtime:{available:true,model:'本地测试模型'},wecom_cli:{ available:state === 'ready', identity_verified:state === 'ready', binding_state:state, operations:5 }})
  if (path === '/assistant/tasks' && method === 'POST') { prompts.push(request.postDataJSON()); return reply(task) }
  if (path === '/assistant/tasks') return reply([])
  if (path === '/imports/wecom/status') {
    if (retryStatus) { retryStatus = false; return r.abort() }
    return reply({binding_state:state,available:state === 'ready',identity_verified:state === 'ready',configured:state !== 'unbound',
      operations:5,requires_password_change:state === 'password_required',message:state === 'unavailable' ? '连接暂时不可用' : ''})
  }
  if (path === '/wecom-personal/bind') {
    ticket++
    return reply({state:'pending',session_id:'session-'+ticket,expires_at:Math.floor(Date.now()/1000)+90,link:'https://work.weixin.qq.com/auth'})
  }
  if (path.match(/^\/wecom-personal\/bind\/.+\/qr$/)) return r.fulfill({contentType:'image/png',body:qr})
  if (path.startsWith('/wecom-personal/bind/')) {
    if (method === 'DELETE') return reply({state:'cancelled'})
    if (phase === 'ready') state = 'ready'
    return reply({state:phase,binding_state:phase,identity_verified:phase === 'ready'})
  }
  if (path === '/imports/wecom/sources') return reply(sources)
  if (path === '/imports/wecom/search') {
    if (expireSearch) { expireSearch = false; state = 'expired'; sources = []; return reply({ binding_state:state },40301,'个人授权已过期') }
    const term = request.postDataJSON().keywords
    return reply({items:[row(term+'资料甲','selection'),row(term+'资料乙','selection')]})
  }
  if (path === '/imports/wecom/preview') {
    const body = request.postDataJSON()
    const item = row('读取资料'+(sequence+1), body.url?.includes('sheet')?'choose_table':'ready', body.url)
    if (body.table_id) Object.assign(item,{sample_rows:[['示例','T01']],columns:['姓名','工号'],row_count:1,page_count:null})
    sources.unshift(item)
    return reply(item)
  }
  if (path === '/imports/wecom/confirm') {
    const body = request.postDataJSON()
    confirms.push(body)
    sources.find(item => item.id === body.source_id).state = 'imported'
    return reply({id:confirms.length})
  }
  if (path === '/imports/wecom/attach') {
    const body = request.postDataJSON()
    attachments.push(body)
    if (body.destination === 'roster') return reply({id:'p',revision:'r',rows:[{name:'员工样例',action:'create'}],create_count:1,state:'pending'})
    return reply({files:body.source_ids.map(id => ({id,filename:'快照'+Number(id)+'.csv',size:120}))})
  }
  return reply({ items:[], count:0 })
})
const page=await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror',e=>errors.push(e.message))
const button=(name,scope=page)=>scope.getByRole('button',{name,exact:true})
const dialog=page.locator('.wecom-picker:visible')
const code=dialog.getByAltText('用本人企业微信扫描授权')
const links=dialog.getByLabel('企微资料链接')
const input=page.getByLabel('向小聚描述需求')
const check=(name,value)=>{ assert.ok(value,name); console.log('PASS',name) }
const open=async()=>{await button('从企业微信导入').click();await dialog.waitFor()}
const close=async()=>{await button('关闭',dialog).click();await dialog.waitFor({state:'hidden'})}
const snap=async name=>{await page.waitForTimeout(340);await page.screenshot({path:out+'/'+name+'.png'})}
const fits=()=>dialog.evaluate(n=>n.getBoundingClientRect().right <= innerWidth+1 && n.querySelector('.el-dialog__body').scrollWidth <= n.querySelector('.el-dialog__body').clientWidth+1)
try {
  await page.goto(web+'/imports')
  await open()
  await code.waitFor()
  check('未绑定仅点一次自动获取本人二维码',ticket === 1 && !await links.count())
  await close()
  await page.waitForTimeout(1200)
  check('关闭停止轮询，仅取消本次临时扫码会话',requests.some(x=>x.method==='DELETE' && x.path.endsWith('session-1')) && !requests.some(x=>x.method==='DELETE'&&x.path.endsWith('binding')))
  phase = 'expired'
  await open()
  await button('重新获取二维码',dialog).waitFor()
  check('二维码失效后不循环请求', ticket === 2 && !await code.count())
  phase = 'ready'
  await button('重新获取二维码',dialog).click()
  await links.waitFor()
  check('扫码成功返回当前资料选择器', ticket === 3 && !await code.count())
  await links.fill('https://doc.weixin.qq.com/doc/first\nhttps://doc.weixin.qq.com/doc/second')
  await button('读取预览',dialog).click()
  await dialog.locator('.preview').nth(1).waitFor()
  await button('选择可用资料',dialog).click()
  check('多链接可以预览并选择，确认前不保存', !confirms.length && await dialog.locator('input:checked').count() === 2)
  await button('保存所选资料',dialog).click()
  await dialog.getByText('已保存快照',{exact:true}).last().waitFor()
  check('多选保存逐项对应正确来源', confirms.length === 2 && confirms[0].source_id !== confirms[1].source_id)
  await links.fill('https://doc.weixin.qq.com/smartsheet/sheet')
  await button('读取预览',dialog).click()
  await dialog.locator('.el-select').click()
  await page.getByRole('option',{name:'员工资料（2 条）'}).click()
  await button('读取这个子表',dialog).click()
  await dialog.getByText('T01').waitFor()
  check('表格按明确选择的子表展示样例', await dialog.getByText('T01').isVisible())
  await snap('imports')
  await close()
  await open()
  await links.waitFor()
  check('已有授权直接重用',ticket === 3)
  await dialog.getByRole('tab',{name:'搜索我的资料'}).click()
  await dialog.getByLabel('企微资料关键词').fill('巡检')
  expireSearch = true
  await button('搜索',dialog).click()
  await button('重新扫码',dialog).waitFor()
  check('读取授权过期后先暂停，等待本人手动重新扫码', ticket === 3 && !await code.count())
  await button('重新扫码',dialog).click()
  await code.waitFor()
  await dialog.getByText('巡检资料甲').waitFor()
  check('实际过期才重新授权，恢复此前搜索',ticket === 4 && await dialog.getByLabel('企微资料关键词').inputValue() === '巡检')
  await dialog.getByLabel('选择 巡检资料甲').check()
  await dialog.getByLabel('选择 巡检资料乙').check()
  await button('读取选中的 2 份',dialog).click()
  await dialog.locator('.preview').nth(1).waitFor()
  await close()
  state = 'password_required'
  await open()
  await button('先修改本人密码',dialog).waitFor()
  check('须先修改密码时不请求二维码', ticket===4)
  await close()
  state = 'unavailable'
  await open()
  await button('重新核验',dialog).waitFor()
  check('服务不可用不重绑', ticket===4)
  retryStatus = true
  await button('重新核验',dialog).click()
  await dialog.getByText(/网络异常/).waitFor()
  check('网络故障不重绑', ticket===4)
  await close()
  state = 'ready'
  user = 2
  revision++
  await page.goto(web+'/xiaoju/'+sid)
  await input.fill('我的原始草稿')
  await open()
  await button('选择可用资料',dialog).click()
  await button('添加到对话',dialog).click()
  await dialog.waitFor({state:'hidden'})
  await page.locator('.files .file').nth(1).waitFor()
  check('无资料导入菜单仍可添加本人企微附件，传会话 ID、不发送',attachments[0].destination==='assistant'&&attachments[0].session_id===sid && !prompts.length && await input.inputValue()==='我的原始草稿')
  check('普通企微附件不会强制开业务',await button('公司业务').getAttribute('aria-pressed')==='false')
  await page.setViewportSize({width:320,height:814})
  await page.goto(web+'/account')
  await page.locator('.xj-copilot-btn').click()
  await input.fill('抽屉草稿')
  state='unbound'
  await open()
  await code.waitFor()
  check('手机显示可信授权入口',await dialog.getByRole('link',{name:/在手机上/}).isVisible() && await fits())
  await links.waitFor()
  await snap('drawer')
  check('320px 弹窗无横向溢出',await fits())
  await button('选择可用资料',dialog).click()
  await button('添加到对话',dialog).click()
  await dialog.waitFor({state:'hidden'})
  check('扫码后抽屉保留草稿且仅附加资料',await input.inputValue()==='抽屉草稿' && !prompts.length && !attachments.at(-1).session_id)
  await page.goto(web + '/hr?tab=employees')
  await open()
  await button('选择可用资料',dialog).click()
  await button('预览档案变更',dialog).click()
  await page.locator('.roster-review').waitFor()
  check('人事入口合并到待确认单，不经过资料池、不自动写入',attachments.at(-1).destination==='roster' && confirms.length===2 && !requests.some(e=>e.path.endsWith('/p/confirm')))
  await page.goto(web+'/xiaoju')
  state='identity_mismatch'
  phase='pending'
  await open()
  await button('重新扫码',dialog).waitFor()
  check('企业或员工不一致时不自动扫码', !await code.count())
  await button('重新扫码',dialog).click()
  await code.waitFor()
  revision++
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')))
  await dialog.waitFor({state:'detached'})
  check('账号授权变化关闭旧二维码并清空选择',!await page.locator('.wecom-picker').count())
  check('无脚本错误',!errors.length)
} catch(e) { console.error(errors);await snap('failure');throw e }
finally { await browser.close() }
