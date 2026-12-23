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
let owner = 1, review = false, failOnce = true, slow
const documents = [], reads = []
const scanName = '投标资料扫描件.pdf'
const scan = {name:scanName, mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n% synthetic file picker\n%%EOF')}
const dept = { code: 'OPS', name: '项目部' }
const company = { code: 'TECH', name: '技术部' }
const main = { id: 1, name: '方案模板', reviewer_roles: [], children: [{ id: 2, name: '投标文件' }] }
const suggest = { title: 'AI 预读结果', source: 'rule', category: '方案模板', tags: [], preview: '文件内容', chars: 4 }
await ctx.route('**/health', route => route.fulfill({ json: { status: 'ok',mode:'mock' } }))
await ctx.route('**/api/v1/**', async route => {
  const req = route.request(), url = new URL(req.url()), endpoint = url.pathname.slice(7)
  const ok = data => route.fulfill({ json: { code: 0, data } })
  const available = owner === 1 ? [dept,company] : owner === 2 ? [dept] : [company]
  const visible = documents.filter(d => available.some(item => d.department_code === item.code))
  if (req.method()==='GET') reads.push(endpoint)
  if (endpoint === '/auth/me') return ok({ id: owner, name: '合成账号', menus: ['kb'], roles: [],
    buttons: [], dept_name: available[0].name, dept_code: available[0].code, workbench_enabled:true, permission_revision:String(owner) })
  if (endpoint === '/kb/meta') await metaReady
  if (endpoint === '/kb/meta') return ok({ departments: available,
    can_manage:false, total_docs:visible.length, my_uploads:visible.filter(d=>d.owner===owner).length, import_review_enabled:review })
  if (endpoint === '/kb/tree') return ok([main])
  if (endpoint === '/kb/docs' && req.method() === 'GET') {
    const scope = url.searchParams.get('scope')
    return ok(visible.filter(d => scope === 'mine' ? d.owner === owner : d.status === 'published'))
  }
  if (endpoint.startsWith('/kb/docs/') && req.method() === 'GET') {
    const d = visible.find(item => endpoint.endsWith('/' + item.id))
    if (!d) return route.fulfill({ status:404, json:{code:40401, message:'文档不存在'} })
    return ok({...d, chunks:[], content_text:'', file:{filename:d.title,url:'/api/v1/files/81/download?exp=1&sig=fixture'}})
  }
  if (endpoint === '/kb/suggest') {
    suggestions.push(req.method())
    if (suggestions.length === 1) { slow = route; return }
    return ok(suggest)
  }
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
    const status = review ? 'pending' : 'published'
    const doc = { id:80 + writes.length, title:name, owner, status, status_name:review?'待审核':'已发布',
      category:main.name, tags:[], department_code:department, department_name:available.find(d=>d.code===department)?.name,
      visibility:'dept', original_only:name === scanName, duplicate:name === '重复.txt' }
    if (!doc.duplicate) documents.push(doc)
    return ok({id:doc.id,title:name,status,original_only:doc.original_only,duplicate:doc.duplicate})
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
  await input.setInputFiles([fixture('先入库.txt'),fixture('需重试.txt'),scan,fixture('重复.txt')])
  await button('直接导入 4 份',dlg).click()
  await dlg.getByText(/读取中断/).first().waitFor()
  await button('直接导入',dlg).waitFor()
  pass('批量结束仅保留失败项',await dlg.locator('li.current').count()===1 &&
    await dlg.getByText('需重试.txt',{exact:true}).isVisible() && writes.length===5)
  const summary=await dlg.innerText()
  pass('批量结果按所选部门区分发布、重复与仅保存原件',writes.slice(1).every(row=>row.department==='TECH') &&
    /技术部.*已发布\s*2\s*份/.test(summary) && /重复\s*1\s*份/.test(summary) && /1 份仅保存原件.*标题/.test(summary))
  pass('扫描件无正文不误报已识别', !/已识别|智能提取完成|仅本人可见/.test(summary))
  await shot('retry')
  await submit('直接导入')
  pass('重试不会重传已成功的文件',writes.length===6 && writes.at(-1).name==='需重试.txt' &&
    writes.filter(r=>r.name==='先入库.txt').length===1 && suggestions.length===2)
  await page.getByRole('tab',{name:/我上传的/}).click()
  await page.getByText(scanName,{exact:true}).first().waitFor()
  pass('本人上传的扫描件列在所选部门文档中', await page.locator('.el-table__row').filter({hasText:scanName}).getByText('技术部').first().isVisible())
  pass('仅使用知识库原文档接口',reads.filter(s=>s.startsWith('/kb/direct/')).length===0)
  owner=3
  await page.reload()
  await page.getByRole('tab',{name:'浏览与检索'}).click()
  await page.getByLabel('检索知识库').fill('投标资料扫描件')
  await page.getByRole('button',{name:'阅读 '+scanName}).click()
  const preview = page.locator('.el-drawer:visible')
  await preview.getByText(/未提取正文/).waitFor()
  pass('同部门成员可按标题找到扫描件，详情如实标记原件', (await preview.innerText()).includes(scanName) && !/已识别|仅本人可见/.test(await preview.innerText()))
  const ready = page.waitForEvent('download')
  await button('下载原件',preview).click()
  await ready
  pass('原件下载使用当前会话',downloads.length===1 && downloads[0].owner===3 && downloads[0].authorization==='Bearer fixture-only')
  await shot('original')
  await page.keyboard.press('Escape')
  await preview.waitFor({state:'hidden'})
  await page.getByLabel('检索知识库').fill('模拟项目技术投标文件')
  await page.getByRole('button',{name:'阅读 '+path.basename(large)}).waitFor()
  pass('已发布投标文件可在所选部门直接检索',documents.find(d=>d.title===path.basename(large))?.department_code==='TECH')
  review=true
  owner=2
  await page.reload()
  await page.getByText('这里还没有文档',{exact:true}).waitFor()
  pass('切换至未授权部门，旧原件与受限文档不可见',!(await page.innerText('body')).includes(scanName) &&
    !(await page.innerText('body')).includes(path.basename(large)) && !await button('下载原件').count())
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
