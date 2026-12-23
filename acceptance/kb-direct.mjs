// Only synthetic files and local browser routes. No upload to the company's servers.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15348'
assert.ok(['localhost', '127.0.0.1'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/kb-direct'
fs.mkdirSync(out, { recursive: true })
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-direct-'))
const large = path.join(tmp, '模拟项目技术投标文件.docx')
// A minimal valid Word package with an uncompressed custom XML part.
execFileSync('python3', ['-c', `
import sys,zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_STORED) as z:
    z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>项目交付测试，投标人须提供法定代表人身份证复印件。</w:t></w:r></w:p></w:body></w:document>')
    z.writestr("customXml/padding.xml", b"<x>" + b"x" * 34_810_000 + b"</x>")
`, large])
assert.equal((fs.statSync(large).size / 1024 ** 2).toFixed(1), '33.2')
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1290, height: 910 }, locale: 'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token', 'fixture-only'))
const page = await ctx.newPage()
page.setDefaultTimeout(7000)
const errors = [], writes = [], suggestions = [], downloads = []
let releaseMeta
const metaReady = new Promise(resolve => { releaseMeta = resolve })
page.on('pageerror', e => errors.push(e.message))
let owner = 1, review = false, failOnce = true, slow, privateFile
const dept = { code: 'OPS', name: '项目部' }
const company = { code: 'TECH', name: '技术部' }
const main = { id: 1, name: '方案模板', reviewer_roles: [], children: [{ id: 2, name: '投标文件' }] }
const suggest = { title: 'AI 预读结果', source: 'rule', category: '方案模板', tags: [], preview: '文件内容', chars: 4 }
await ctx.route('**/health', route => route.fulfill({ json: { status: 'ok',mode:'mock' } }))
await ctx.route('**/api/v1/**', async route => {
  const req = route.request(), url = new URL(req.url()), endpoint = url.pathname.slice(7)
  const ok = data => route.fulfill({ json: { code: 0, data } })
  if (endpoint === '/auth/me') return ok({ id: owner, name: '合成账号', menus: ['kb'], roles: [],
    buttons: [], dept_name: dept.name, dept_code: dept.code, workbench_enabled:true, permission_revision:String(owner) })
  if (endpoint === '/kb/meta') await metaReady
  if (endpoint === '/kb/meta') return ok({ departments: owner === 1 ? [dept,company] : [dept],
    can_manage:false, total_docs:0, my_uploads:0, import_review_enabled:review })
  if (endpoint === '/kb/tree') return ok([main])
  if (endpoint === '/kb/docs' && req.method() === 'GET') return ok([])
  if (endpoint === '/kb/suggest') {
    suggestions.push(req.method())
    if (suggestions.length === 1) { slow = route; return }
    return ok(suggest)
  }
  if (endpoint === '/kb/direct/private') return ok({ items: owner === 1 && privateFile ? [privateFile] : [] })
  if (endpoint === '/files/81/download') {
    downloads.push({ owner, authorization:req.headers().authorization })
    return route.fulfill({ status: 200, contentType:'application/octet-stream', headers:{
      'Content-Disposition': 'attachment; filename="mock.txt"' }, body:'fixture' })
  }
  if (req.method() !== 'GET' && endpoint.startsWith('/kb/')) {
    const raw = req.postDataBuffer() || Buffer.alloc(0)
    const text = raw.subarray(0, 1024).toString() + raw.subarray(-1024).toString()
    const name = text.match(/filename="([^"]*)"/)?.[1] || ''
    const department = text.match(/name="department_code"\r\n\r\n([^\r]*)/)?.[1] || ''
    writes.push({ owner, endpoint, name, department, format:req.headers()['content-type'] || '' })
    if (endpoint !== '/kb/direct') return route.fulfill({ status:403, json:{ code:40301, message:'意外的提交接口' } })
    if (name === '授权变化.txt') return route.fulfill({ status:403,json:{code:40301,message:'无权上传到该部门'} })
    if (name === '需重试.txt' && failOnce) {
      failOnce = false
      return route.fulfill({ status:502, json:{ code:50201, message:'读取中断，请重试' } })
    }
    const status = name === '原件资料.txt' ? 'private' : review ? 'pending' : 'published'
    if (status === 'private') privateFile = { id:81, title:'保留原件测试', created_at:'2026-12-23T12:00:00+08:00',
      size:18, file:{ filename:name, url:'/api/v1/files/81/download?exp=1&sig=fixture' } }
    return ok({ id:80 + writes.length, title:name, status, duplicate:name === '重复.txt' })
  }
  return ok({items:[],counts:{pending:0},count:0})
})
const button = (name,base=page) => base.getByRole('button',{name,exact:true})
const dlg = page.locator('.el-dialog:visible').filter({hasText:'上传文档到知识库'})
const toggle = dlg.getByRole('switch',{name:'AI 智能整理'})
const input = dlg.locator('input[type=file]')
const fixture = name => ({name, mimeType:'text/plain',buffer:Buffer.from('合成测试内容，不包含任何员工资料。')})
const shot = name => page.screenshot({path:path.join(out,name+'.png'), animations:'disabled'})
const pass = (label,valid) => { assert.ok(valid,label);console.log('PASS',label) }
async function open() {
  await button('上传文档').click()
  await toggle.waitFor({state:'attached'})
}
async function chooseTech() {
  await dlg.getByLabel('导入部门').click()
  await page.getByRole('option',{name:company.name, exact:true}).click()
}
async function submit(label) {
  await button(label,dlg).click()
  await dlg.waitFor({state:'hidden'})
}
try {
  await page.goto(web+'/kb', { waitUntil:'domcontentloaded' })
  await button('上传文档').waitFor()
  pass('慢网下在部门信息返回前不打开无归属的上传弹窗',await button('上传文档').isDisabled())
  releaseMeta()
  await open()
  pass('默认关闭 AI 智能整理',!await toggle.isChecked())
  await input.setInputFiles(large)
  await dlg.getByText('33.2 MB',{exact:true}).waitFor()
  pass('选择 33.2 MB Word 时不预读、不写入',!suggestions.length && !writes.length && !await dlg.locator('.kbf').count())
  await chooseTech()
  await shot('direct')
  await submit('直接导入')
  await page.getByText(/已发布\s*1\s*份/).first().waitFor()
  pass('大文件按所选部门仅提交一次原文件',!suggestions.length && writes.length===1 && writes[0].name===path.basename(large)
    && writes[0].department==='TECH' && writes[0].format.startsWith('multipart/form-data'))
  await open()
  await input.setInputFiles(fixture('切换模式.txt'))
  await Promise.all([page.waitForRequest(r=>r.url().endsWith('/kb/suggest')),toggle.click()])
  pass('仅开启后预读，仍未写入',suggestions.length===1 && writes.length===1)
  await toggle.click()
  if (slow) await slow.fulfill({json:{code:0,data:suggest}}).catch(()=>{})
  await button('直接导入',dlg).waitFor()
  pass('关闭开关后忽略迟到的预读响应并保留原件',!await toggle.isChecked() &&
    await dlg.getByText('切换模式.txt',{exact:true}).isVisible() && !await dlg.locator('.kbf').count())
  await toggle.click()
  await dlg.locator('.kbf').waitFor()
  await button('取消',dlg).click()
  await dlg.waitFor({state:'hidden'})
  await open()
  pass('重新打开弹窗恢复默认且清除旧文件',!await toggle.isChecked() && !await dlg.locator('li.current').count())
  await chooseTech()
  await input.setInputFiles(['先入库.txt','需重试.txt','原件资料.txt','重复.txt'].map(fixture))
  await button('直接导入 4 份',dlg).click()
  await dlg.getByText(/读取中断/).first().waitFor()
  await button('直接导入',dlg).waitFor()
  pass('批量结束仅保留失败项',await dlg.locator('li.current').count()===1 &&
    await dlg.getByText('需重试.txt',{exact:true}).isVisible() && writes.length===5)
  pass('批量结果不串部门，显示重复及个人原件统计',writes.slice(1).every(row=>row.department==='TECH') &&
    /仅本人可见\s*1\s*份/.test(await page.innerText('body')) && /重复\s*1\s*份/.test(await page.innerText('body')))
  await shot('retry')
  await submit('直接导入')
  pass('重试不会重传已成功的文件',writes.length===6 && writes.at(-1).name==='需重试.txt' &&
    writes.filter(r=>r.name==='先入库.txt').length===1 && suggestions.length===2)
  await page.getByRole('tab',{name:/我上传的/}).click()
  const mine = page.getByLabel('仅本人可见的原件')
  await mine.waitFor()
  pass('仅本人可见的原件区域可访问',/保留原件测试|原件资料.txt/.test(await mine.innerText()))
  const ready = page.waitForEvent('download')
  await button('下载原件',mine).click()
  await ready
  pass('下载原件使用当前会话',downloads.length===1 && downloads[0].owner===1 && downloads[0].authorization==='Bearer fixture-only')
  await shot('private')
  review=true
  owner=2
  await page.reload()
  await page.getByRole('tab',{name:/我上传的/}).click()
  await page.getByText('暂无',{exact:false}).first().waitFor()
  pass('切换账号不显示之前的原件',!/(保留原件测试|原件资料.txt)/.test(await page.innerText('body')) &&
    !await button('下载原件').count())
  await page.setViewportSize({width:320,height:740})
  await open()
  await input.setInputFiles(fixture('移动端测试资料.txt'))
  pass('窄屏没有横向溢出',await dlg.evaluate(d=>d.scrollWidth<=d.clientWidth+1 && d.getBoundingClientRect().right<=innerWidth))
  await shot('mobile')
  await submit('直接导入')
  await page.getByText(/待审核\s*1\s*份/).first().waitFor()
  pass('原审核开关开启时如实显示待审核',writes.at(-1).department==='OPS' && writes.at(-1).owner===2)
  await open()
  await input.setInputFiles([fixture('授权变化.txt'),fixture('不得继续.txt')])
  await button('直接导入 2 份',dlg).click()
  await dlg.getByText(/权限已变化/).waitFor()
  pass('权限撤销立即停止继续导入，不向其他部门重投',writes.at(-1).name==='授权变化.txt' &&
    writes.filter(w=>w.name==='授权变化.txt').length===1 && !writes.some(w=>w.name==='不得继续.txt'))
  pass('直接导入始终与 AI 提交隔离',writes.every(w=>w.endpoint==='/kb/direct') && suggestions.length===2)
  pass('没有未捕获错误',errors.length===0)
} catch(error) {
  await shot('failure').catch(()=>{})
  console.log('路径与批次数量', writes.map(r=>[r.endpoint,r.name,r.department]),suggestions.length)
  throw error
} finally {
  await browser.close()
  fs.rmSync(tmp,{recursive:true,force:true})
}
