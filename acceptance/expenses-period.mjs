// 在项目根目录运行 node acceptance/expenses-period.mjs。需要 frontend、acceptance 依赖和 Chromium，可用 CHROME_BIN 指定。
// 只挂载实际的报销页面。所有接口都在离线浏览器中拦截，无需启动工作台或登录。
import assert from 'node:assert/strict'
import { cp, mkdtemp, realpath, rm, symlink, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const { chromium } = createRequire(import.meta.url)('playwright')
const frontend = fileURLToPath(new URL('../frontend/', import.meta.url))
const ui = createRequire(join(frontend, 'package.json'))
const { build } = ui('vite')
const vue = ui('@vitejs/plugin-vue')
const origin = 'https://expenses.test'
const endpoint = '/api/v1/expenses'
const month = ['2028-02-01', '2028-02-29']
const year = ['2028-01-01', '2028-12-31']

async function bundle() {
  const root = await mkdtemp(join(await realpath(tmpdir()), 'jc-expenses-'))
  try {
    await cp(join(frontend, 'src'), join(root, 'src'), { recursive: true })
    await symlink(join(frontend, 'node_modules'), join(root, 'node_modules'), 'dir')
    await writeFile(join(root, 'index.html'), '<meta charset="utf-8"><div id="app"></div><script type="module" src="/test.js"></script>')
    await writeFile(join(root, 'test.js'), `
      import { createApp } from 'vue'
      import { createPinia } from 'pinia'
      import { createRouter, createMemoryHistory } from 'vue-router'
      import ElementPlus from 'element-plus'
      import zhCn from 'element-plus/es/locale/lang/zh-cn'
      import 'element-plus/dist/index.css'
      import '@/styles/theme.css'
      import components from '@/components'
      import Expenses from '@/views/Expenses.vue'
      const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: Expenses }] })
      createApp(Expenses).use(createPinia()).use(router).use(ElementPlus, { locale: zhCn }).use(components).mount('#app')
    `)
    const { output } = await build({
      root, configFile: false, envFile: false, logLevel: 'error', plugins: [vue()],
      resolve: { alias: { '@': join(root, 'src') } },
      build: { write: false, minify: false },
    })
    return new Map(output.map(file => ['/' + file.fileName, file.code ?? file.source]))
  } finally {
    await rm(root, { recursive: true, force: true })
  }
}

const assets = await bundle()
const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_BIN || undefined })
try {
  const page = await browser.newPage({ offline: true, serviceWorkers: 'block', timezoneId: 'Asia/Shanghai',
    locale: 'zh-CN', viewport: { width: 1500, height: 1100 } })
  await page.clock.install({ time: new Date('2028-02-15T04:00:00Z') })
  page.setDefaultTimeout(7000)
  const errors = [], calls = []
  page.on('pageerror', error => errors.push(error.message))
  let version = 1, hold, failQuery = false
  await page.route('**/*', async route => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname === '/' ? '/index.html' : url.pathname
    if (url.origin === origin && request.method() === 'GET') {
      if (assets.has(path)) {
        const contentType = path.endsWith('.js') ? 'text/javascript' : path.endsWith('.css') ? 'text/css' : 'text/html'
        return route.fulfill({ body: assets.get(path), contentType })
      }
      const ok = data => route.fulfill({ json: { code: 0, data } })
      if (path === endpoint + '/options') return ok({ projects: [], depts: [], categories: [] })
      if ([endpoint, endpoint + '/stats', endpoint + '/export'].includes(path)) {
        const params = Object.fromEntries(url.searchParams)
        const id = version
        calls.push({ path, params, id })
        if (path === endpoint + '/export') return route.fulfill({
          body: 'mock', contentType: 'application/octet-stream', headers: { 'content-disposition': 'attachment; filename="test.xlsx"' },
        })
        if (hold) await hold
        if (failQuery) return route.fulfill({ json: { code: 50001, message: '模拟查询失败' } })
        const amount = id * 10000
        if (path === endpoint + '/stats') return ok({
          start: params.start, end: params.end, kpi: { total_amount: amount, total_count: 1 },
          by_project: [{ key: 'P1', name: '项目甲', amount: amount * 0.8 }, { key: 'P2', name: '项目乙', amount: amount * 0.2 }],
        })
        return ok({ items: [{ id, approval_no: 'TEST-' + id, status: 2, amount, expense_date: params.start }],
          total: 1, summary: { amount } })
      }
    }
    errors.push('意外请求 ' + path)
    return route.abort()
  })
  const download = page.getByRole('button', { name: '导出 xlsx' })
  const mode = page.getByRole('combobox', { name: '报销统计周期' })
  const matches = suffix => r => new URL(r.url()).pathname === endpoint + suffix
  function assertRange(path, range) {
    const { params } = calls.findLast(c => c.path === endpoint + path)
    assert.deepEqual([params.start, params.end], range, '查询范围 ' + path)
    return params
  }
  async function checkView(range) {
    await page.getByText('TEST-' + version, { exact: true }).waitFor()
    await page.locator('.kpi .v').first().filter({ hasText: String(version) + '.00' }).waitFor()
    await page.getByText(range.join(' ~ '), { exact: true }).waitFor()
    assert.equal(assertRange('', range).page, '1')
    assertRange('/stats', range)
    assert.equal(await download.isEnabled(), true)
  }
  async function waitRendered(responses) {
    await Promise.all(responses.map(async pending => (await pending).finished()))
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  }
  async function checkExport(range) {
    const [file] = await Promise.all([page.waitForEvent('download'), download.click()])
    assert.equal(file.suggestedFilename(), 'test.xlsx')
    const params = assertRange('/export', range)
    const { page: _page, page_size: _size, ...filters } = assertRange('', range)
    assert.deepEqual(params, filters)
    await file.delete()
  }
  async function switchMode(label) {
    version++
    await mode.press('Enter')
    await Promise.all([page.waitForRequest(matches('')), page.waitForRequest(matches('/stats')),
      page.getByRole('option', { name: label, exact: true }).click()])
  }

  await page.goto(origin)
  await checkView(month)
  await checkExport(month)
  console.log('PASS 默认统计、列表与导出均为闰年二月')

  let release
  hold = new Promise(resolve => { release = resolve })
  await switchMode('按年')
  assert.equal(await download.isDisabled(), true)
  assert.equal(await page.locator('.kpi').count(), 0)
  assertRange('', year)
  assertRange('/stats', year)
  hold = null
  await switchMode('按月')
  await checkView(month)
  const stale = ['', '/stats'].map(suffix => page.waitForResponse(matches(suffix)))
  release()
  await waitRendered(stale)
  await checkView(month)
  await checkExport(month)
  console.log('PASS 按年请求晚于切回同月的请求返回，旧列表和统计均未覆盖新值')

  await switchMode('按年')
  await checkView(year)
  await checkExport(year)
  await switchMode('按月')
  await checkView(month)
  console.log('PASS 年度导出范围正确，切回按月恢复二月')

  const canvas = page.locator('.chart-wrap canvas').first()
  await canvas.waitFor()
  const point = await canvas.evaluate(el => ({ x: Math.round(el.clientWidth / 2), y: Math.round(el.clientHeight / 4) }))
  await page.waitForFunction(({ x, y }) => document.querySelector('.chart-wrap canvas')
    .getContext('2d').getImageData(x, y, 1, 1).data[3] > 0, point)
  version++
  await Promise.all([page.waitForRequest(matches('')), canvas.click({ position: point })])
  await page.getByText('TEST-' + version, { exact: true }).waitFor()
  assert.equal(assertRange('', month).project, 'P1')
  await checkExport(month)
  console.log('PASS 项目首条柱形下钻与导出选中正确项目')

  failQuery = true
  const failures = ['', '/stats'].map(suffix => page.waitForResponse(matches(suffix)))
  await switchMode('按年')
  await waitRendered(failures)
  assert.equal(await page.locator('.kpi, .el-table__body .el-table__row').count(), 0)
  assert.equal(await page.locator('.sumline b').first().innerText(), '0')
  failQuery = false
  await switchMode('按月')
  await checkView(month)
  console.log('PASS 查询失败清除旧明细和统计，切回按月后可正常恢复')
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
}
