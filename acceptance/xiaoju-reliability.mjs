// 只在本地模拟弱网、并行任务与同名选择，不连接任何业务系统。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import fs from 'node:fs'
const base = process.env.WEB || 'http://127.0.0.1:15198'
assert.equal(new URL(base).hostname, '127.0.0.1')
const out = process.env.OUT || '/tmp/xiaoju-reliability'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1366, height: 940 }, locale: 'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token', 'local-synthetic-user'))
const session = 'b'.repeat(32), other = 'c'.repeat(32), taskId = 'a'.repeat(32), pick = 'e'.repeat(32)
const status = { id: taskId, state: 'running', message: '正在生成', session_id: session, steps: [] }
let choose = { id: pick, state: 'waiting_input', message: '请选定任务', session_id: other, selection: {
  count: 2, matches: [301, 302].map(id => ({ id, title: '移动欠费催收', project_name: '一键报警', owner_name: '项目成员' + id,
    can_feedback: true, due_date: '2026-12-22' })) } }
let attempts = [], polls = 0, finished = false, selected = null, posted = false
const errors = []
await ctx.route('**/api/v1/**', async r => {
  const req = r.request()
  const path = new URL(req.url()).pathname.replace('/api/v1', '')
  const data = v => r.fulfill({ json: { code: 0, message: 'ok', data: v } })
  if (path === '/auth/me') return data({ id: 11, name: '验收用户', menus: [], buttons: [] })
  if (path === '/assistant/catalog') return data({ connectors: [], runtime: { available: true, model: 'test', models: ['test'], thinking: 'medium' } })
  if (path === '/assistant/sessions') return data([{ id: other, title: '选择任务', updated_at: Date.now()/1000, pending: { [pick]: selected ? 'confirm' : 'choose' } },
    ...(posted ? [{ id: session, title: '出报表', active_task_id: finished ? null : taskId, updated_at: Date.now()/1000 }] : [])])
  if (path === '/assistant/sessions/' + session) return data({ id: session, last_task_id: taskId, messages: [{ role: 'user', text: '出报表', task_id: taskId }] })
  if (path === '/assistant/sessions/' + other) return data({ id: other, last_task_id: pick, messages: [
    { role: 'user', text: '给移动催费写反馈', task_id: pick }, { role: 'assistant', text: '请选定任务', task_id: pick }] })
  if (path === '/assistant/tasks' && req.method() === 'POST') {
    attempts.push(req.postDataJSON().request_id)
    if (attempts.length === 1) return r.abort('failed')
    posted = true
    return data(status)
  }
  if (path === '/assistant/tasks') return data([])
  if (path === '/assistant/tasks/' + pick) return data(choose)
  if (path === '/assistant/tasks/' + pick + '/choose-feedback') {
    selected = req.postDataJSON().task_id
    choose = { ...choose, selection: null, state: 'awaiting_confirmation', message: '请核对反馈', business_actions: [
      { id: '1'.repeat(32), task_id: pick, state: 'pending', title: '填写反馈', operation_id: 'operations.operation_feedback',
        targets: { 任务: '移动欠费催收', 项目: '一键报警', 负责人: '项目成员' + selected, 当前状态: '进行中', 当前进度: 20, 截止日期: '2026-12-22' },
        request: { body: { content: '演练' } }, fields: [{ key: 'content', type: 'textarea', label: '反馈内容', required: true }],
        expires_at: Date.now() / 1000 + 1800 }] }
    return data(choose)
  }
  if (path.endsWith('/stream')) return r.abort('failed')
  if (path === '/assistant/tasks/' + taskId) {
    polls++
    if (polls === 1) return r.abort('failed')
    return data(finished ? { ...status, state: 'succeeded', message: '报表已经完成' } : status)
  }
  return data({})
})
const page = await ctx.newPage()
page.setDefaultTimeout(12000)
page.on('pageerror', e => errors.push(e.message))
const btn = name => page.getByRole('button', { name, exact: true })
const input = page.getByLabel('向小聚描述需求')
function check(ok, title) { assert.ok(ok, title); console.log('PASS', title) }
try {
  await page.goto(base + '/xiaoju')
  await page.locator('.attention').waitFor()
  await input.fill('出报表')
  const error = page.waitForEvent('requestfailed', r => r.url().endsWith('/assistant/tasks'))
  await btn('发送需求').click()
  await error
  await page.waitForFunction(() => document.querySelector('.composer textarea')?.value === '出报表')
  check(await input.inputValue() === '出报表', '网络错误后恢复原问题')
  await btn('发送需求').click()
  await page.locator('.execution-card[data-task-state=running]').waitFor()
  check(attempts.length === 2 && attempts[0] === attempts[1] && /^[a-f0-9]{32}$/.test(attempts[0]), '重试沿用相同请求号')
  await page.waitForResponse(r => r.url().endsWith('/tasks/' + taskId) && r.status() === 200)
  check(polls >= 2, '流中断且首次轮询失败后仍能恢复')
  await input.fill('对话一草稿')
  check(await btn('停止执行').isVisible(), '已输入补充要求时仍可停止')
  await page.locator('.attention').click()
  check(await page.locator('.ct').count() === 1, '可筛选待处理对话')
  await page.locator('.ct').filter({ hasText: '选择任务' }).click()
  await page.locator('.choices button').first().waitFor()
  check(await input.inputValue() === '', '切换对话不串草稿')
  await page.locator('.el-message').first().waitFor({ state: 'hidden' })
  await page.screenshot({ path: out + '/choice.png' })
  await page.locator('.choices button').last().click()
  await page.getByLabel('反馈内容').waitFor()
  check(selected === 302 && (await page.locator('.business-action').innerText()).includes('项目成员302'), '同名任务按选定编号准备，仍等待确认')
  await page.getByLabel('反馈内容').fill('尚未保存的人工修订')
  await input.fill('对话二草稿')
  await page.locator('.attention').click()
  finished = true
  await page.locator('.ct').filter({ hasText: '出报表' }).click()
  await page.getByText('报表已经完成', { exact: true }).first().waitFor()
  check(await input.inputValue() === '对话一草稿', '后台任务完成后恢复正确对话及原草稿')
  await page.locator('.ct').filter({ hasText: '选择任务' }).click()
  await page.getByLabel('反馈内容').waitFor()
  check(await page.getByLabel('反馈内容').inputValue() === '尚未保存的人工修订' && await input.inputValue() === '对话二草稿', '切回后恢复未提交的人工修订，仍须保存和确认')
  check(!errors.length, '无浏览器脚本错误')
} catch (e) { await page.screenshot({ path: out + '/failure.png' }); throw e } finally { await browser.close() }
