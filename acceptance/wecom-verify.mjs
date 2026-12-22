// 模拟扫码和同步。仅本地页面，禁止访问真实企业微信或业务库。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['localhost', '127.0.0.1'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/wecom-verify'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({channel:'chrome',headless:true})
const context = await browser.newContext({ viewport: {width:1280,height:860},locale:'zh-CN' })
await context.addInitScript(() => localStorage.setItem('jc_token','synthetic-verification-only'))
const verified = {available:true,configured:true,binding_state:'ready',identity_verified:true,operations:3}
const offline = {available:false,binding_state:'unbound',configured:false}
const mismatch = {available:false,binding_state:'identity_mismatch',identity_verified:false,message:'其他账号识别信息'}
const unknown = {available:false,binding_state:'identity_unverified',identity_verified:false,message:'其他账号识别信息'}
const calls = [], errors = []
const qr = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aWaUAAAAASUVORK5CYII=','base64')
let status = offline, scan = {state:'failed',...mismatch}, response = null, serial = 0
let denyAt = '', syncStatus = verified
await context.route('**/health', route=>route.fulfill({json:{status:'ok',mode:'mock'}}))
await context.route('**/api/v1/**',route=>{
  const req = route.request(), url = new URL(req.url()), path = url.pathname.slice(7)
  calls.push(path)
  if (url.searchParams.get('replace') === 'true') calls.push('manual-replacement')
  const ok = data=>route.fulfill({json:{code:0,data}}).catch(()=>{})
  if (path === '/auth/me') return ok({id:1, name:'当前员工', menus:['imports'],roles:[],buttons:[],workbench_enabled:true})
  if (path === '/imports') return ok({items:[],total:0,page_size:20,counts:{}})
  if (path === '/account/approvals') return ok({items:[]})
  if (path === '/assistant/catalog') return ok({connectors:[],runtime:{available:true,model:'界面验收'},wecom_cli:status})
  if (path === '/assistant/sessions/' + 'a'.repeat(32)) return ok({
    id:'a'.repeat(32),last_task_id:'b'.repeat(32),messages:[{role:'assistant',text:'企微资料',task_id:'b'.repeat(32)}],
  })
  if (path === '/assistant/tasks/' + 'b'.repeat(32)) return ok({
    state:'succeeded', id:'b'.repeat(32),session_id:'a'.repeat(32),message:'其他账号识别信息',
    business_results:[{title:'旧企微数据',data_source:'wecom_cli',message:'旧收件人'}],
    business_actions:[{id:'c'.repeat(32),operation_id:'wecom_cli.mail.send',state:'pending',title:'旧收件人'}],
  })
  if (path === '/assistant/tasks' || path === '/assistant/sessions') return ok([])
  if (path === denyAt) {
    denyAt = ''
    return route.fulfill({status:403,json:{code:40301,data:mismatch,message:mismatch.message}})
  }
  if (path === '/imports/wecom/status') {
    if (status === 'network_error') return route.abort()
    return ok(status)
  }
  if (path === '/wecom-personal/bind') {
    serial++
    return ok(response || {session_id:'verify-'+serial,state:'pending',expires_at:Date.now()/1000+45})
  }
  if (/^\/wecom-personal\/bind\/.+\/qr$/.test(path)) return route.fulfill({contentType:'image/png',body:qr})
  if (path.startsWith('/wecom-personal/bind/')) return ok(req.method()==='DELETE'?{state:'cancelled'}:scan)
  if (path === '/imports/wecom/sources') return ok([{id:'f'.repeat(32),title:'已核实的快照',state:'ready'}])
  if (path === '/wecom-personal/sync/items') return ok({status:{bound:true,...syncStatus},items:[{id:1,title:'本人待办示例'}]})
  if (path === '/wecom-personal/sync/run') return ok({todo:{items:1}})
  return ok({})
})
const page=await context.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror',e=>errors.push(e.message))
const dialog = page.locator('.wecom-picker:visible')
const button = (name, root=page)=>root.getByRole('button',{name,exact:true})
const retry = button('重新扫码',dialog)
const qrImage = dialog.getByAltText('用本人企业微信扫描授权')
const check=(name,ok)=>{assert.ok(ok,name);console.log('PASS',name)}
const count = path=>calls.filter(value=>value===path).length
const close = async()=>{await button('关闭',dialog).click();await dialog.waitFor({state:'hidden'})}
const open = async()=>{await button('从企业微信导入').click();await dialog.waitFor()}
const inSession = async()=>!page.url().includes('/login') && await page.evaluate(()=>localStorage.getItem('jc_token')==='synthetic-verification-only')
const snapshot = async name=>{await page.waitForTimeout(350);await page.screenshot({path:out+'/'+name+'.png'})}
const noLeak = async()=> !/其他账号识别信息|已核实的快照/.test(await page.locator('body').innerText()) && !await dialog.locator('.source-picker').count()
try {
  await page.goto(web+'/imports')
  await open()
  await qrImage.waitFor()
  await retry.waitFor()
  await snapshot('mismatch')
  check('扫码企业或员工不一致时拒绝，提示使用本人身份', (await dialog.innerText()).includes('不一致') && await noLeak())
  await page.waitForTimeout(1600)
  check('未发生自动重扫或内容读取，工作台保持登录', serial===1 && count('/imports/wecom/sources')===0 && await inSession())
  scan = {state:'failed',...unknown}
  await retry.click()
  await retry.waitFor()
  check('无法核实企业和员工时拒绝且不泄露标识', (await dialog.innerText()).includes('无法核实') && await noLeak() && serial===2 && await inSession())
  status = unknown
  await button('重新核验',dialog).click()
  await retry.waitFor()
  check('身份信息不足时允许只读复核，不额外请求二维码',serial===2 && !await qrImage.count() && count('/imports/wecom/sources')===0)
  await close()
  for (const [label, info] of [
    ['缺少核验字段', {available:true,configured:true}],
    ['未通过核验', {...verified,identity_verified:false}],
    ['非布尔身份标志', {...verified,identity_verified:'true'}],
    ['已过期', {...verified,binding_state:'expired'}],
    ['企业不一致', {...verified,binding_state:'identity_mismatch'}],
  ]) {
    status = info
    await open()
    await retry.waitFor()
    check(label+'不读取来源也不自动重新扫码',serial===2 && count('/imports/wecom/sources')===0 && await noLeak() && await inSession())
    await close()
  }
  status = offline
  response = {state:'ready',identity_verified:false}
  await open()
  await retry.waitFor()
  check('复用连接回执未核实也不放行',await noLeak() && count('/imports/wecom/sources')===0)
  await close()
  response = {state:'ready',identity_verified:true}
  await open()
  await retry.waitFor()
  check('扫码成功后重新读取状态，最终状态不符时拒绝',await noLeak() && count('/imports/wecom/sources')===0)
  await close()
  status = 'network_error'
  const attempts = serial
  await open()
  await button('重新核验',dialog).waitFor()
  check('网络错误不清登录也不请求新二维码', await inSession() && await noLeak() && attempts===serial)
  status = verified
  await button('重新核验',dialog).click()
  await dialog.getByText('已核实的快照').waitFor()
  check('仅在最终身份和连接均核实后读取',count('/imports/wecom/sources')===1)
  denyAt = '/imports/wecom/attach'
  await close()
  await page.goto(web+'/xiaoju')
  await open()
  await button('选择可用资料',dialog).click()
  await button('添加到对话',dialog).click()
  await retry.waitFor()
  check('后续授权拒绝立即清除预览，不添加附件也不退出账号',await noLeak() && !await page.locator('.files .file').count() && await inSession())
  check('授权拒绝后侧栏不再显示可用状态', !await page.locator('.cli.on').count())
  await close()
  status = {...verified,identity_verified:false}
  await page.goto(web + '/account')
  const sync = button('立即同步')
  await button('核对个人连接').waitFor()
  await page.getByText(/无法核实企业和员工身份/).waitFor()
  check('个人中心未核实不发起同步明细读取', count('/wecom-personal/sync/items')===0 && await sync.isDisabled())
  status = verified
  syncStatus = {...verified,identity_verified:false}
  await page.reload()
  await page.getByText(/无法核实企业和员工身份/).waitFor()
  check('同步明细返回未核验状态时隐藏数据', !await page.getByText('本人待办示例').count() && await sync.isDisabled())
  syncStatus = verified
  await page.reload()
  await page.getByText('本人待办示例').waitFor()
  check('有效绑定可查看本人待办',await sync.isEnabled())
  status = mismatch
  await sync.click()
  await page.getByText(/扫码的企业或员工身份/).waitFor()
  check('点击同步再次核实，异常时清除旧内容且不请求写入', count('/wecom-personal/sync/run')===0 && !await page.getByText('本人待办示例').count() && await inSession())
  await page.goto(web+'/xiaoju/'+'a'.repeat(32))
  await page.getByText(/请先核验本人的企业微信连接/).first().waitFor()
  check('旧授权未核实则不渲染企微明细、个人回执与待执行卡', !/旧企微数据|旧收件人|其他账号识别信息/.test(await page.locator('body').innerText()) &&
    !await page.locator('.business-result,.business-action').count())
  status=unknown
  response=null
  scan={state:'pending'}
  await open()
  await retry.waitFor()
  check('只读复核期间从不替换已有授权',count('manual-replacement')===0)
  await retry.click()
  await qrImage.waitFor()
  check('本人手动点击重新扫码才允许重新核实旧授权',count('manual-replacement')===1)
  await close()
  status=mismatch
  await page.setViewportSize({width:320,height:820})
  await page.goto(web+'/xiaoju')
  await open()
  await retry.waitFor()
  await snapshot('mobile')
  check('320px 身份提示和操作无溢出', await dialog.evaluate(el=>el.getBoundingClientRect().right <= innerWidth && el.scrollWidth<=el.clientWidth+1))
  check('无登录调用、退出或页面错误',!errors.length && calls.every(path=>!['/auth/logout','/auth/login','/auth/wecom/oauth'].includes(path)) && await inSession())
} catch(e) {
  console.log(errors)
  await snapshot('failure')
  throw e
} finally {await browser.close()}
