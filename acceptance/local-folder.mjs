// 使用临时目录的合成样本。拦截全部业务请求，验证仅提交明确选中的文件且不带本机路径。
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const web = process.env.WEB || 'http://127.0.0.1:17339'
assert.ok(['localhost', '127.0.0.1'].includes(new URL(web).hostname))
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'local-selection-'))
const directory = path.join(root, '合成目录')
const longName = '试点交接记录'.repeat(14) + '.txt'
for (const name of ['华东/蓝色方案.txt', '华南/蓝色方案.txt', '华南/' + longName, '.隐藏/不可见.txt',
  '财务/账户密码.xlsx', 'token.txt', 'credentials.csv', 'node_modules/依赖.txt', '临时.zip', '~$稿件.docx', '空.txt']) {
  const target = path.join(directory, name)
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, name === '空.txt' ? '' : 'synthetic-only')
}
const browser = await chromium.launch({ channel: 'chrome', headless: true })
try {
  for (const [entry, width, fallback] of [['/xiaoju', 1360, false], ['/account', 320, false], ['/imports', 360, false], ['/xiaoju', 320, true]]) {
    const ctx = await browser.newContext({ viewport: { width, height: 720 }, locale: 'zh-CN', reducedMotion: 'reduce' })
    const uploads = [], pageErrors = [], requests = []
    await ctx.addInitScript(noFolders => {
      localStorage.setItem('jc_token', 'synthetic-ui-only')
      if (noFolders) delete HTMLInputElement.prototype.webkitdirectory
      window.uploaded = []
      const append = FormData.prototype.append
      FormData.prototype.append = function (field, value, ...rest) {
        if (value instanceof File) window.uploaded.push({ name: value.name, path: value.webkitRelativePath || '' })
        return append.call(this, field, value, ...rest)
      }
    }, fallback)
    await ctx.route('**/*', route => {
      const req = route.request(), url = new URL(req.url())
      if (url.origin !== new URL(web).origin) return route.abort()
      if (url.pathname === '/health') return route.fulfill({ json: { status: 'ok', mode: 'mock' } })
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const endpoint = url.pathname.slice(7), ok = data => route.fulfill({ json: { code: 0, data } })
      if (req.method() === 'POST' && ['/assistant/business/files', '/imports'].includes(endpoint)) {
        uploads.push(endpoint)
        return ok({ id: String(uploads.length).padStart(32, '0'), filename: '资料.txt', size: 14,
          route_name: '合成资料', status_name: '已保存', actions: [] })
      }
      requests.push([req.url(), req.postData() || ''])
      if (endpoint === '/auth/me') return ok({ id: 1, name: '本地验收', menus: ['imports', 'portal'], buttons: [], permission_revision: 'r1' })
      if (endpoint === '/assistant/catalog') return ok({ connectors: [], runtime: { available: true, model: '验收模型' } })
      if (endpoint === '/imports/limits') return ok({ zip_bytes: 50000000, zip_files: 500 })
      if (endpoint === '/imports') return ok({ items: [], count: 0, total: 0, counts: {} })
      if (endpoint === '/assistant/sessions' || endpoint === '/assistant/tasks') return ok([])
      return ok({ items: [], count: 0 })
    })
    const page = await ctx.newPage()
    page.on('pageerror', e => pageErrors.push(e.message))
    page.setDefaultTimeout(6500)
    await page.goto(web + entry)
    if (entry === '/account') await page.locator('.xj-copilot-btn').click()
    const open = () => page.locator('.local-entry:visible').first().click()
    const picker = page.locator('.local-picker:visible').last()
    const click = name => picker.getByRole('button', { name, exact: true }).click()
    const choose = () => fallback
      ? picker.locator('input[type=file]:not([webkitdirectory])').setInputFiles(['蓝色方案.txt', '会议笔记.txt', 'passwords.csv'].map(name =>
        ({ name, mimeType: 'text/plain', buffer: Buffer.from('synthetic-only') })))
      : picker.locator('input[webkitdirectory]').setInputFiles(directory)
    const count = async n => {
      await picker.locator('.local-list label').nth(n - 1).waitFor()
      assert.equal(await picker.locator('.local-list label').count(), n)
    }
    const fits = () => picker.evaluate(el => {
      const rect = el.getBoundingClientRect()
      return rect.left >= -1 && rect.right <= innerWidth + 1 && rect.bottom <= innerHeight + 1 &&
        [el, ...el.querySelectorAll('.local-list,.local-content,.local-actions')].every(n => n.scrollWidth <= n.clientWidth + 1)
    })
    await open()
    await choose()
    await count(fallback ? 2 : 3)
    assert.equal(await picker.locator('input:checked').count(), 0)
    assert.doesNotMatch(await picker.innerText(), /token\.txt|credentials\.csv|passwords\.csv|不可见\.txt|依赖\.txt|账户密码\.xlsx|临时\.zip|空\.txt/)
    assert.ok(await fits(), entry + ' 列表在窄屏内完整展示')
    await picker.getByRole('searchbox').fill(fallback ? '蓝色' : '华东')
    await count(1)
    await picker.locator('input[type=checkbox]').first().check()
    await click('核对已选文件')
    assert.equal(uploads.length, 0)
    await page.evaluate(() => window.dispatchEvent(new StorageEvent('storage', { key: 'jc_session_revision' })))
    await page.locator('.local-content').waitFor({ state: 'hidden' })
    assert.equal(uploads.length, 0)
    await open()
    await picker.getByText('已选 0 份', { exact: false }).waitFor()
    await choose()
    await count(fallback ? 2 : 3)
    await picker.getByRole('searchbox').fill('蓝色')
    await count(fallback ? 1 : 2)
    await picker.locator('input[type=checkbox]').first().check()
    await picker.getByRole('searchbox').fill(fallback ? '会议' : '试点')
    await count(1)
    await picker.locator('input[type=checkbox]').first().check()
    await click('核对已选文件')
    await count(2)
    assert.ok(await fits(), entry + ' 核对清单在窄屏内完整展示')
    assert.equal(uploads.length, 0)
    assert.deepEqual(await page.evaluate(() => window.uploaded), [])
    assert.doesNotMatch(JSON.stringify(requests) + JSON.stringify(await ctx.storageState()), /蓝色方案|合成目录|华南|华东|试点交接记录/)
    if (process.env.OUT) {
      fs.mkdirSync(process.env.OUT, { recursive: true })
      await page.screenshot({ path: path.join(process.env.OUT, 'folder-' + entry.slice(1) + '-' + width + '.png') })
    }
    await click(entry === '/imports' ? '确认上传到资料导入' : '确认添加到小聚')
    await page.waitForFunction(() => window.uploaded.length === 2)
    await page.locator('.local-content').waitFor({ state: 'hidden' })
    assert.deepEqual(uploads, Array(2).fill(entry === '/imports' ? '/imports' : '/assistant/business/files'))
    const result = await page.evaluate(() => window.uploaded)
    assert.deepEqual(result.map(f => f.name).sort(), ['蓝色方案.txt', fallback ? '会议笔记.txt' : longName].sort())
    assert.ok(result.every(f => !f.path))
    assert.deepEqual(pageErrors, [])
    console.log('PASS', entry, width, fallback ? '多文件回退' : '文件夹', '检索、勾选、切号清理、隐私、确认上传')
    await ctx.close()
  }
} finally {
  await browser.close()
  fs.rmSync(root, { recursive: true, force: true })
}
