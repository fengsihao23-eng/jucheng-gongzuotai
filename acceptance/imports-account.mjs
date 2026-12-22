// 合成账号和导入回执，仅运行本地页面，不接入真实账号或文件。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import fs from 'node:fs'

const web = process.env.WEB || 'http://127.0.0.1:15872'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/imports-account'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1360, height: 940 }, locale: 'zh-CN' })
await ctx.addInitScript(() => {
  if (!localStorage.getItem('jc_session_revision')) {
    localStorage.setItem('jc_token', 'fake-session-1')
    localStorage.setItem('jc_session_revision', '1')
  }
})
const privateRow = {
  id: 100, filename: '个人档案-测试.txt', uploader_id: 1, sensitive: true, stage: 'private', status: 'private', route_name: '个人资料', status_name: '仅本人可见',
  next_step: '检测到人事档案，仅上传本人可查看原件。已停止智能整理、知识入库和转交。', actions: ['withdraw'],
  file: { url: '/api/v1/files/example' }, suggestion: {},
}
const withdrawn = { ...privateRow, id: 101, stage: 'withdrawn', filename: '已撤回的资料', file: null, status_name: '已撤回', actions: [], next_step: '资料已撤回，仅保留操作回执。' }
const normal = { id: 102, filename: '普通文档-测试.txt', file: { url: '/api/v1/files/test' }, status_name: '已处理', status: 'done', actions: ['withdraw'], suggestion: { preview: '先前账号的资料' } }
const errors = [], submitted = [], cache = []
let staleRenewal = false, profile = 1, rev = 1, paused, entered, pauseWhat, release
function hold(which) {
  pauseWhat = which
  paused = new Promise(resolve => { release = resolve })
  return new Promise(resolve => { entered = resolve })
}
async function pause(which) {
  if (pauseWhat !== which) return
  pauseWhat = ''
  entered()
  await paused
}
await ctx.route('**/health', r => r.fulfill({ json: { mode: 'mock', status: 'ok' } }))
await ctx.route('**/api/v1/**', async r => {
  const req = r.request(), url = new URL(req.url()), path = url.pathname.slice(7)
  const ok = (data, headers) => r.fulfill({ json: { code: 0, data }, headers }).catch(() => {})
  const owner = profile
  if (path === '/auth/me') return ok({ id: owner, name: '账号' + owner, permission_revision: String(rev), menus: ['imports', 'kb'], roles: [], buttons: owner === 1 ? ['imports:handle'] : [] })
  if (path === '/imports/limits') return ok({ zip_bytes: 524288000, zip_files: 100 })
  if (path === '/imports' && req.method() === 'POST') {
    submitted.push(owner)
    await pause('upload')
    return ok({ ...privateRow, batches: [privateRow] })
  }
  if (path === '/imports') {
    const scope = url.searchParams.get('scope')
    cache.push(req.headers()['cache-control'])
    const list = scope === 'pool' ? [{ ...normal, filename: '慢请求数据.txt' }] : owner === 1
      ? [privateRow, withdrawn, normal, { ...privateRow, uploader_id: 89, id: 929, filename: '其他账号的档案.txt' }] : [{ ...normal, id: 203, filename: '新账号资料-' + owner + '.txt' }]
    await pause(scope)
    return ok({ is_handler: owner === 1, counts: {}, items: list, total: list.length, page_size: 20 }, scope === 'pool' || staleRenewal ? { 'x-refresh-token': 'fake-renewed' } : {})
  }
  return ok({ items: [], count: 0 })
})
const page = await ctx.newPage()
page.on('pageerror', e => errors.push(e.message))
page.setDefaultTimeout(5000)
const check = (name, condition) => { assert.ok(condition, name); console.log('PASS', name) }
const row = name => page.locator('.el-table__row:visible,.card:visible').filter({ hasText: name })
const snap = async name => { await page.screenshot({ path: out + '/' + name + '.png' }) }
try {
  await page.goto(web + '/imports')
  await row('个人档案-测试').waitFor()
  check('上传前显示个人档案提示', await page.getByText('员工登记表等个人档案请在人事模块处理，勿作为共享知识上传。', { exact: true }).isVisible())
  for (const width of [1360, 390, 320]) {
    await page.setViewportSize({ width, height: 950 })
    await row('个人档案-测试').waitFor()
    const head = row('个人档案-测试'), old = row('已撤回的资料')
    check(width + 'px 个人资料只有原件和撤回', await head.locator('button').count() === 1 && await head.locator('a.fn').count() === 1 && (await head.innerText()).includes('停止智能整理'))
    check(width + 'px 已撤回资料不提供链接和操作', await old.locator('a,button').count() === 0)
    await snap('privacy-' + width)
    if (width < 500) check(width + 'px 顶栏不换行', await page.evaluate(() =>
      ['.avatar', '.xj-full-btn', '.xj-copilot-btn', '.crumb'].every(sel => {
        const el = document.querySelector(sel)
        return el.scrollHeight <= 34 && el.scrollWidth <= el.clientWidth + 1
      })))
  }
  await page.setViewportSize({ width: 1360, height: 950 })
  check('旧响应含其他账号个人档案时不展示', await row('其他账号的档案').count() === 0)
  const waitTab = hold('pool')
  await page.getByRole('tab', { name: '待整理池' }).click()
  await waitTab
  await page.getByRole('tab', { name: '我的导入' }).click()
  await row('个人档案-测试').waitFor()
  release()
  await page.waitForTimeout(200)
  check('切换标签后迟到的列表不覆盖当前记录', await row('慢请求').count() === 0)
  check('同一会话允许正常续期', await page.evaluate(() => localStorage.getItem('jc_token') === 'fake-renewed'))
  check('导入查询禁用缓存', cache.length > 2 && cache.every(value => value === 'no-store'))
  const file = { name: '模拟档案.txt', mimeType: 'text/plain', buffer: Buffer.from('fixture') }
  await page.locator('.drop input[type="file"]').setInputFiles(file)
  await page.locator('.queue').getByText(/停止智能整理/).waitFor()
  check('个人资料上传回执不宣称进入整理队列', !(await page.locator('.queue').innerText()).includes('识别中'))
  await row('普通文档-测试').getByText('详情').click()
  await page.getByText('先前账号的资料').waitFor()
  profile = 2
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await row('新账号资料-2').waitFor()
  check('账号变化清除旧账号列表、详情、上传回执、处理人页签', !(await page.locator('body').innerText()).match(/先前账号的资料|个人档案-测试|普通文档-测试|待整理池|模拟档案/))
  const waitUpload = hold('upload')
  await page.locator('.drop input[type="file"]').setInputFiles([file, { ...file, name: '下一份.txt' }])
  await waitUpload
  profile = 3
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await row('新账号资料-3').waitFor()
  release()
  await page.waitForTimeout(350)
  check('切账号后终止之前的剩余批量上传', submitted.join(',') === '1,2' && await page.locator('.queue').count() === 0)
  const other = await ctx.newPage()
  await other.goto(web + '/account')
  profile = 4
  await other.evaluate(() => {
    localStorage.setItem('jc_token', 'fake-session-4')
    localStorage.setItem('jc_session_revision', '4')
  })
  await row('新账号资料-4').waitFor()
  check('另一标签页切账号后重建导入页', await row('新账号资料-3').count() === 0)
  await row('新账号资料-4').getByText('详情').click()
  await page.getByText('先前账号的资料').waitFor()
  rev++
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await page.getByText('先前账号的资料').waitFor({ state: 'hidden' })
  check('权限变化后旧详情自动关闭', !await page.locator('.el-dialog:visible').count())
  await page.goto(web + '/imports?tab=pool')
  await row('新账号资料-4').waitFor()
  check('旧入口切入普通账号后回到我的导入', await page.getByRole('tab', { name: '我的导入' }).getAttribute('aria-selected') === 'true' && !await page.getByRole('tab', { name: '待整理池' }).count())
  await other.close()
  staleRenewal = true
  const pending = hold('mine')
  await page.getByRole('button', { name: '刷新进度' }).click()
  await pending
  await page.evaluate(() => {
    localStorage.setItem('jc_token', 'fake-session-5')
    localStorage.setItem('jc_session_revision', '5')
  })
  release()
  await page.waitForTimeout(220)
  check('迟到响应不能续期覆盖新账号', await page.evaluate(() => localStorage.getItem('jc_token') === 'fake-session-5'))
  check('无浏览器脚本错误', !errors.length)
} catch (e) {
  console.error(errors)
  await snap('failure')
  throw e
} finally { await browser.close() }
