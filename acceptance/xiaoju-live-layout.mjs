// 执行中展开时间线。接口全由本地夹具接管，绝不向工作台写入测试反馈。
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const web = process.env.WEB || 'http://127.0.0.1:15202'
assert.equal(new URL(web).hostname, '127.0.0.1')
const out = process.env.OUT || '/tmp/xiaoju-live-layout'
fs.mkdirSync(out, { recursive: true })
const prompt = '帮我在运营项目里找到一键报警项目下面的移动催费任务，填写反馈：今天已经联系移动公司，对方表示正在走内部审批流程，预计本周五反馈。下一步安排下周一继续跟进。\n\n你自己查找对应任务，准备好后让我确认，我需要能够直接修改你填写的内容。'
const sid = 'b'.repeat(32), id = 'a'.repeat(32)
const rows = [
  ['prepare_task_feedback', '匹配项目和任务，核对反馈要求', '当前账号未找到与项目、任务名称和指定编号相符的任务，请核对。'],
  ['list_business_capabilities', '查找可执行的业务功能', '已找到运营项目下的任务查询入口'],
  ['describe_business_operation', '读取业务字段和权限', '已核对项目可见范围'],
  ['execute_business_operation', '查询运营项目', '已定位到一键报警项目'],
  ['execute_business_operation', '查找项目任务', '已读取当前项目的任务清单'],
  ['execute_business_operation', '核对任务详情和最新进度', '移动欠费催收落地'],
  ['describe_business_operation', '核对可填写的反馈字段', '已检查任务状态及必填项'],
  ['prepare_task_feedback', '准备反馈确认卡', ''],
]
const task = {
  id, session_id: sid, state: 'running', message: '正在执行',
  steps: rows.map(([tool, label, message], i) => ({ tool, label, message,
    state: i === 0 ? 'pending' : i === 7 ? 'running' : 'succeeded', duration_ms: i === 7 ? null : 271 + i * 36 })),
  business_results: [{ title: '运营项目与重点任务 · 查询任务', ok: true, message: '已核对任务详情', data: {} }],
}
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const results = [], errors = []
async function run(drawer) {
  const ctx = await browser.newContext({ viewport: { width: 1354, height: 953 }, locale: 'zh-CN', reducedMotion: 'reduce' })
  await ctx.addInitScript(() => localStorage.setItem('jc_token', 'synthetic-ui-only'))
  let started = !drawer
  await ctx.route('**/health', r => r.fulfill({ json: { status: 'ok', mode: 'mock' } }))
  await ctx.route('**/api/v1/**', r => {
    const endpoint = new URL(r.request().url()).pathname.slice(7)
    const ok = data => r.fulfill({ json: { code: 0, data } })
    if (endpoint === '/auth/me') return ok({ id: 1, name: '界面验收', menus: ['portal'], buttons: [] })
    if (endpoint === '/assistant/catalog') return ok({ connectors: [], runtime: { available: true, models: ['DeepSeek v4.1 Flash'], model: 'DeepSeek v4.1 Flash', thinking: 'high' } })
    if (endpoint === '/assistant/sessions') return ok(started ? [{ id: sid, active_task_id: id, title: '运营项目任务反馈', updated_at: Date.now() / 1000 }] : [])
    if (endpoint === '/assistant/sessions/' + sid) return ok({ id: sid, model: 'DeepSeek v4.1 Flash', thinking: 'high', last_task_id: id, messages: [{ role: 'user', text: prompt, task_id: id }] })
    if (endpoint === '/assistant/tasks') {
      if (r.request().method() === 'GET') return ok([])
      started = true
      return ok(task)
    }
    if (endpoint === '/assistant/tasks/' + id) return ok(task)
    if (endpoint.endsWith('/stream')) return r.fulfill({ contentType: 'text/event-stream', body: 'event: task\ndata: ' + JSON.stringify(task) + '\n\n' })
    return ok({ items: [], count: 0 })
  })
  const page = await ctx.newPage()
  page.setDefaultTimeout(8000)
  page.on('pageerror', e => errors.push(e.message))
  await page.goto(web + (drawer ? '/account' : '/xiaoju/' + sid))
  if (drawer) {
    await page.locator('.xj-copilot-btn').click()
    await page.locator('.dr-welcome').waitFor()
    await page.locator('.dr-shell textarea').fill(prompt)
    await page.locator('.dr-shell [aria-label="发送需求"]').click()
  }
  const card = page.locator('.execution-card')
  const toggle = card.locator('.proc-hd')
  await toggle.waitFor()
  for (const width of drawer ? [1354, 390, 320] : [1354, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: width > 800 ? 953 : 844 })
    await page.waitForTimeout(drawer ? 360 : 90)
    for (const open of [false, true]) {
      if ((await toggle.getAttribute('aria-expanded') === 'true') !== open) await toggle.click()
      await page.waitForTimeout(100)
      const box = await card.evaluate(el => {
        const rect = n => n.getBoundingClientRect()
        const a = rect(el), b = rect(el.parentElement), header = rect(el.querySelector('.proc-hd'))
        const panel = rect(el.querySelector('.proc-bd'))
        const receipt = rect(el.parentElement.querySelector('.receipts'))
        const label = rect(el.querySelector('.lbl'))
        const tag = rect(el.querySelector('.kind'))
        return { width: a.width, height: a.height, parent: b.width, receiptGap: receipt.top - a.bottom,
          contained: Math.max(header.bottom, panel.bottom) <= a.bottom + 1,
          labelLines: Math.round(label.height / parseFloat(getComputedStyle(el.querySelector('.lbl')).fontSize) / 1.5),
          tagHeight: tag.height, overflow: el.scrollWidth - el.clientWidth, top: a.top, right: a.right }
      })
      const key = (drawer ? 'drawer-' : 'chat-') + width + (open ? '-expanded' : '-closed')
      results.push({ key, ...box })
      if (open && [1354, 390, 320].includes(width)) {
        await page.locator(drawer ? '.dr-feed' : '.scroll').evaluate(el => { el.scrollTop = el.scrollHeight })
        await page.waitForTimeout(100)
        await page.screenshot({ path: path.join(out, key + '.png'), animations: 'disabled' })
      }
      console.log(key, box.width, box.height, box.receiptGap, box.labelLines)
      fs.writeFileSync(path.join(out, 'geometry.json'), JSON.stringify(results, null, 2))
      assert.ok(box.width >= box.parent - 2 && box.height >= 29 && box.contained && box.overflow <= 1, key + ' 步骤容器必须包住进度条和展开内容')
      assert.ok(box.receiptGap >= 7 && box.right <= width + 1, key + ' 回执应在步骤下方且不越界')
      if (open) {
        assert.equal(await card.locator('.steps li').count(), 8)
        assert.ok(box.labelLines <= 2 && box.tagHeight <= 24, key + ' 标签与步骤文字应横排')
      }
    }
  }
  await page.setViewportSize({ width: 1354, height: 953 })
  const receipt = page.locator('.receipts')
  await receipt.locator('summary').click()
  await receipt.locator('.business-result').waitFor()
  assert.ok(await card.evaluate(el => el.getBoundingClientRect().bottom <= el.parentElement.querySelector('.receipts').getBoundingClientRect().top))
  if (!drawer) {
    await receipt.locator('summary').click()
    await page.setViewportSize({ width: 1354, height: 1060 })
    await page.locator('.scroll').evaluate(el => { el.scrollTop = 0 })
    await page.waitForTimeout(200)
    await page.screenshot({ path: path.join(out, 'desktop.png'), animations: 'disabled' })
  }
  await ctx.close()
}
try {
  await run(false)
  await run(true)
  assert.deepEqual(errors, [])
  console.log('PASS', results.length, '个布局状态')
} finally { await browser.close() }
