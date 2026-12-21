// 合成报表及文件输出回归。所有请求只在本机浏览器内应答。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15872'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/xiaoju-output'
fs.mkdirSync(out, { recursive: true })
const sid = 'e'.repeat(32), tid = 'f'.repeat(32)
const rows = Array.from({ length: 16 }, (_, i) => ({ name: '项目' + i, value: i }))
rows[0] = { name: '甲|一', value: 0.004 }
rows[1] = { name: '乙', value: null }
rows[2] = { name: '丙', value: -12.3456 }
rows[3] = { name: '=1+2', value: 0 }
rows[4] = { name: 'X'.repeat(120), value: 123456.789 }
const artifacts = [
  { type: 'chart', id: 'chart', title: '多组对比', subtitle: '年度预算与执行', unit: '元', chartType: 'pie',
    categories: ['第一组', '第二组', '第三组'], series: [{ name: '预算', data: [1, 2, 3] }, { name: '实际', data: [1.2, null, 0.001] }] },
  { type: 'table', id: 'table', title: '项目结算', subtitle: '基于合成数据', rows, columns: [{ key: 'name', title: '项目' }, { key: 'value', title: '金额' }],
    kpis: [{ label: '关键值', value: '12,345,678,901,234.567%' }, { label: '进度', value: '85%' }] },
  { type: 'chart', id: 'trend', title: '经营明细'.repeat(12), chartType: 'line', unit: '元',
    categories: rows.map(r => r.name), series: [{ name: '金额', data: rows.map(r => r.value) }] },
]
const message = '累计 **16 条**\n\n| 标题 | 数值 |\n| --- | ---: |\n| =1+2 | 0.004 |'
const task = { id: tid, session_id: sid, state: 'succeeded', created_at: 100, updated_at: 1600, steps: [{ label: '查询', state: 'succeeded' }], metrics: { latency_ms: 5200 }, message, artifacts }
const history = { id: sid, last_task_id: tid, title: '核对数据', messages: [
  { role: 'user', text: '请核对报表' }, { role: 'assistant', task_id: tid, text: message },
] }
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, locale: 'zh-CN', permissions: ['clipboard-read', 'clipboard-write'] })
await context.addInitScript(() => localStorage.setItem('jc_token', 'local-fixture'))
await context.route('**/api/v1/**', route => {
  const endpoint = new URL(route.request().url()).pathname.slice('/api/v1/'.length)
  const data = ({
    'auth/me': { id: 1, name: '验收', menus: [], buttons: [] },
    'assistant/catalog': { connectors: [], runtime: { available: true, model: '本机测试', models: ['本机测试'] } },
    'assistant/sessions': [{ id: sid, title: '核对数据' }],
    ['assistant/sessions/' + sid]: history,
    ['assistant/tasks/' + tid]: task,
  })[endpoint]
  return route.fulfill({ json: { code: 0, data } })
})
const page = await context.newPage()
page.setDefaultTimeout(6000)
const errors = []
page.on('pageerror', e => errors.push(e.message))
const button = (target, name) => target.getByRole('button', { name, exact: true })
const check = (name, ok) => { assert.ok(ok, name); console.log('PASS', name) }
async function downloadText(target, name) {
  const pending = page.waitForEvent('download')
  await target.click()
  const download = await pending
  assert.ok(download.suggestedFilename().endsWith(name))
  return fs.readFileSync(await download.path(), 'utf8')
}
try {
  await page.goto(web + '/xiaoju/' + sid)
  const chart = page.locator('#artifact-chart'), table = page.locator('#artifact-table')
  await table.waitFor()
  check('耗时不包含用户在确认卡等待的时间', (await page.locator('.proc-hd').innerText()).includes('5 秒'))
  check('多组数据不丢失第二个系列', await chart.locator('.data-note').isVisible())
  check('小额数字不显示为零', (await table.locator('tbody').innerText()).includes('0.004'))
  await button(chart, '查看数据').click()
  check('图表原始数据保留空值、单位与小数', (await chart.innerText()).includes('实际（元）') && (await chart.innerText()).includes('0.001') && (await chart.innerText()).includes('—'))
  await button(chart, '返回图表').click()
  await button(chart, '全屏放大查看').click()
  const modal = page.getByRole('dialog')
  await modal.locator('canvas').waitFor()
  const pending = page.waitForEvent('download')
  await button(modal, '下载高清 PNG').click()
  const bytes = fs.readFileSync(await (await pending).path())
  check('放大图 PNG 使用放大的画布', bytes.readUInt32BE(16) > 1680)
  await page.keyboard.press('Escape')
  await modal.waitFor({ state: 'hidden' })
  await table.locator('th button').last().click()
  check('金额按数值排序、保留原始行号', (await table.locator('tbody tr').first().innerText()).startsWith('3\t丙\t-12.3456'))
  await table.locator('.tbl-more button').click()
  check('展开后空值排在数值后', await table.locator('tbody tr').count() === 16 && (await table.locator('tbody tr').last().innerText()).includes('乙'))
  await table.locator('.tbl-more button').click()
  const filter = table.getByLabel('筛选报表行')
  await filter.fill('404-no-match')
  check('无匹配行时阻止导出空表', await button(table, '导出 CSV').isDisabled())
  await filter.fill('=1+2')
  await button(table, '复制').click()
  const copied = await page.evaluate(() => navigator.clipboard.readText())
  const csv = await downloadText(button(table, '导出 CSV'), '.csv')
  check('表格复制及 CSV 只包含匹配值并保护公式文本', copied.includes("'=1+2\t0") && csv.includes("\"'=1+2\",\"0\"") && !csv.includes('丙'))
  await filter.fill('')
  await button(page, '复制表格').click()
  check('普通回复表格复制保护公式文本', (await page.evaluate(() => navigator.clipboard.readText())).includes("'=1+2\t0.004"))
  for (const [label, extension] of [['Markdown 文档', '.md'], ['可打印网页', '.html']]) {
    await button(page, '导出回复').click()
    const body = await downloadText(page.getByText(label, { exact: true }), extension)
    check(label + '包含全部系列、原指标和来源', ['年度预算与执行', '0.001', '关键值', '12,345,678,901,234.567%', '基于合成数据'].every(v => body.includes(v)))
  }
  for (const width of [320, 390]) {
    await page.setViewportSize({ width, height: 844 })
    await page.waitForTimeout(320)
    const sizes = await page.locator('.art-card,.kpi-tile,.art-hd,.art-ops,.table-actions,.art-titles').evaluateAll(nodes =>
      nodes.filter(n => n.scrollWidth > n.clientWidth + 1).map(n => n.className))
    check(width + 'px 手机按钮、长标题和金额均未溢出', !sizes.length)
    await table.scrollIntoViewIfNeeded()
    await page.screenshot({ path: path.join(out, 'report-' + width + '.png') })
  }
  check('无脚本错误', !errors.length)
} finally { await browser.close() }
