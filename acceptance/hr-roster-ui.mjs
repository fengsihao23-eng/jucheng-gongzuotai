// 仅通过本地合成名单和模拟响应验证人事中心与小聚确认流程。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'
const web = process.env.WEB || 'http://127.0.0.1:15278'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/hr-roster-ui'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1380, height: 960 }, locale: 'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token', 'local-synthetic-only'))
const id = 'a'.repeat(32), sid = 'b'.repeat(32), tid = 'c'.repeat(32)
const employee = { user_id: 9, userid: 'sample', employee_no: 'T001', name: '演示员工', dept_name: '测试组', hire_date: '2026-09-01', education: '本科' }
const base = { ...employee, sheet: '员工一.csv', row: 2, matched_userid: employee.userid, action: 'create', errors: [], warnings: [], changes: [{ label: '学历', field: 'education', after: employee.education }] }
const initial = () => ({ id, state: 'pending', rows: [base], revision: 'e'.repeat(32), create_count: 1, update_count: 0, unchanged_count: 0,
  errors: [], warnings: [], skipped_fields: ['权限'], expires_at: Math.floor(Date.now()/1000) + 1800 })
let offline = false, multi = false, conflict = false
const actions = [1,2].map(i => ({ id: String(i).repeat(32), task_id: tid, state: 'pending', version: 1, title: '核对第' + i + '份业务清单',
  operation_id: 'imports.decision', request: { path: { batch_id: i }, body: { version:1 } }, targets: { 去向: '项目台账', 数量: i, 影响: '处理当前清单' }, expires_at: initial().expires_at }))
let plan = initial(), write = true, member = true, revision = 1, failUpload = true
const employees = [], writes = [], revisions = [], posts = [], reads = [], errors = []
const task = () => multi ? { id: tid, session_id:sid, state: 'awaiting_confirmation', steps: [], message: '两项业务待确认', business_actions: actions } : ({ id: tid, session_id: sid, state: plan.state === 'pending' ? 'awaiting_confirmation' : 'succeeded', steps: [],
  message: plan.state === 'pending' ? '请核对人事档案' : '已处理档案', roster_plan: plan })
await ctx.route('**/health', r => r.fulfill({ json: { mode: 'mock', status: 'ok' } }))
await ctx.route('**/api/v1/**', async r => {
  const req = r.request(), url = new URL(req.url()), path = url.pathname.slice(7)
  const ok = data => r.fulfill({ json: { code: 0, data } })
  if (req.method() === 'GET') reads.push(path)
  if (path === '/auth/me') return ok({ id: 1, name: '验收账号', permission_revision: String(revision), menus: ['hr'], workbench_enabled: true, starter_access: true,
    data_scope: 'dept', sections: { hr: member ? ['overview', 'employees', 'recruit'] : ['overview'] }, roles: [], buttons: write ? ['hr:write'] : [] })
  if (path === '/hr/overview') return ok({ profile_count: employees.length, pending_profile_count: employees.length ? 0 : 1, kpi: { active: employees.length }, turnover: [], headcount: [], structure: {} })
  if (path === '/hr/employees') return ok(employees)
  if (path === '/hr/roster/preview') {
    posts.push(req.postData())
    plan = initial()
    if (req.postData().includes('错行')) plan = { ...plan, rows: [{ ...base, action:'error', errors: ['请核对入职日期'] }], create_count: 0, error_count: 1 }
    return ok(plan)
  }
  if (path === '/hr/roster/' + id + '/revise') {
    const body = req.postDataJSON()
    revisions.push(body)
    plan = { ...initial(), revision: 'f'.repeat(32), rows: [{ ...base, ...body.rows[0], changes: [{ label: '学历', field: 'education', before:'本科', after: body.rows[0].education }] }] }
    return ok(plan)
  }
  if (path === '/hr/roster/' + id + '/confirm') {
    const body = req.postDataJSON()
    if (conflict) return r.fulfill({ json: { code:40901, message:'清单已经更新，请重新读取' } })
    writes.push(body)
    if (body.approve) employees.splice(0, employees.length, { ...employee, education:plan.rows[0].education })
    plan = { id, state: body.approve ? 'executed' : 'cancelled', result: body.approve ? { create_count: 1, update_count: 0 } : null }
    return ok(plan)
  }
  if (path === '/hr/roster/' + id) return ok(plan)
  if (path === '/assistant/business/actions/' + actions[0].id + '/confirm') {
    actions[0] = { ...actions[0], state:'executed' }
    return ok({ action: actions[0] })
  }
  if (path === '/assistant/catalog') return ok({ business_operations: [], connectors: [], runtime: { available: !offline, features: ['roster_preview'], model: '本地模型' } })
  if (path === '/assistant/sessions') return ok([{ id: sid, title: '档案' }])
  if (path === '/assistant/sessions/' + sid) return ok({ id: sid, last_task_id: tid, messages: [{ role: 'user', text: '整理资料' }, { role: 'assistant', text: '请核对人事档案', task_id: tid }] })
  if (path === '/assistant/tasks/' + tid) return ok(task())
  if (path === '/assistant/tasks') {
    if (req.method() === 'POST') {
      const body = req.postDataJSON()
      assert.equal(body.business_enabled, true)
      assert.equal(body.web_search, false)
      return ok(task())
    }
    return ok([])
  }
  if (path === '/assistant/business/files') {
    const name = req.postData().match(/filename="([^"]+)"/)?.[1]
    if (name === 'second.csv' && failUpload) { failUpload = false; return r.fulfill({ json: { code: 40001, message: '模拟失败' } }) }
    return ok({ id: name, filename: name, size: 4 })
  }
  return ok({ items: [], count: 0 })
})
const page = await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror', e => errors.push(e.message))
const check = (name, condition) => { assert.ok(condition, name); console.log('PASS', name) }
const button = (name, root = page) => root.getByRole('button', { name, exact:true })
const snap = async name => { await page.waitForTimeout(320); await page.screenshot({ path: out + '/' + name + '.png' }) }
const review = page.locator('.roster-review')
const upload = page.locator('.hr-files input')
const file = name => ({ name, mimeType: 'text/csv', buffer: Buffer.from('姓名,工号\n演示员工,T001') })
const fits = () => page.locator('.roster-review,.hr-files,.intake,.roster-fields,.file-prompts,.files').evaluateAll(list => list.length &&
  list.every(n => n.scrollWidth <= n.clientWidth+1 && n.getBoundingClientRect().right <= innerWidth+1))
async function refresh() {
  revision++
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('permissions-saved', { detail: { userId: 1 } })))
}
try {
  await page.goto(web + '/hr')
  await button('录入员工档案').waitFor()
  check('未建档时展示指引且不显示越权招聘和考勤', await page.locator('.guide').isVisible() && !await page.getByRole('tab', { name: /招聘|考勤核对/ }).count())
  await button('录入员工档案').click()
  await upload.waitFor({ state:'attached' })
  await upload.setInputFiles([file('first.csv'),file('second.csv')])
  await upload.setInputFiles(file('third.csv'))
  await button('移除 second.csv').click()
  check('登记表多选、追加和移除', await page.locator('.hr-files .selected').count() === 2)
  await snap('roster')
  await button('预览变更').click()
  await review.waitFor()
  check('多文件合并预览，未确认不落档', posts[0].match(/name="file";/g).length === 2 && !writes.length && (await review.innerText()).includes('已忽略 权限'))
  await button('修改', review).click()
  await review.getByLabel('学历', { exact:true }).fill('硕士')
  check('编辑中阻止直接确认', await button('确认写入', review).isDisabled())
  await button('重新核对', review).click()
  await review.getByText('硕士', { exact:true }).waitFor()
  check('修改只提交允许的人事字段和原版本', revisions[0].revision === 'e'.repeat(32) && !('user_id' in revisions[0].rows[0]) && !('dept_name' in revisions[0].rows[0]) && !writes.length)
  await button('确认写入', review).click()
  await page.locator('.person').first().waitFor()
  check('确认使用新版本且刷新计数和名单', writes.length === 1 && writes[0].revision === 'f'.repeat(32) && reads.filter(p=>p==='/hr/overview').length >= 2)
  await button('继续录入').click()
  await button('粘贴文字').click()
  await page.getByLabel('单人资料').fill('姓名：错行，工号：T001')
  await button('预览变更').click()
  await review.waitFor()
  check('文字录入校验失败可修正，不允许提交', (await review.innerText()).includes('请核对入职日期') && await button('确认写入',review).isDisabled())
  await button('取消', review).click()
  await button('继续录入').click()
  check('取消后无写入', writes.at(-1).approve === false)
  await button('填写表单').click()
  await page.locator('.intake').getByLabel('姓名').fill('演示员工')
  await page.locator('.intake').getByLabel('工号').fill('T001')
  await page.locator('.intake').getByLabel('入职日期').fill('2026-09-01')
  await button('预览变更').click()
  await review.waitFor()
  check('表单转为带表头的独立预览', posts.at(-1).includes('2026-09-01'))
  await page.setViewportSize({ width:320,height:820 })
  await button('修改', review).click()
  await snap('mobile-form')
  check('320px 复核表单无溢出', await fits())
  write = false
  await refresh()
  await review.waitFor({ state:'detached' })
  check('撤回写权限立即移除表单和清单', !await page.locator('.intake').count())
  member = false
  await refresh()
  await page.getByRole('tab', { name: '员工档案' }).waitFor({ state: 'detached' })
  check('失去员工分区后移除名单', !await page.locator('.person').count())
  write = member = true
  revision++
  plan = initial()
  await page.goto(web + '/xiaoju/' + sid)
  await review.waitFor()
  check('历史对话恢复核对单', await fits() && (await review.innerText()).includes('演示员工'))
  await snap('chat')
  await button('确认写入',review).click()
  await page.getByText('已处理档案').first().waitFor()
  check('对话确认后重新读取任务回执', reads.filter(p=>p==='/assistant/tasks/'+tid).length >= 2)
  plan = initial()
  await page.goto(web + '/account')
  await page.locator('.xj-copilot-btn').click()
  await page.locator('.dr-chip').filter({ hasText: '录入员工档案' }).click()
  const picker = page.locator('.dr-shell input[type=file][multiple]')
  await picker.setInputFiles([file('first.csv'),file('second.csv')])
  await button('重试').click()
  await button('预览 second.csv').waitFor()
  check('抽屉多选附件，单项失败后可重试', await page.locator('.files .file').count() === 2)
  await button('发送需求').click()
  await review.waitFor()
  await snap('drawer')
  check('抽屉窄屏支持档案核对', await fits())
  write = false
  await refresh()
  await review.waitFor({ state: 'detached' })
  check('抽屉降权后不保留人事操作入口', !await page.locator('.dr-chip').filter({ hasText:'录入员工档案' }).count())
  write = member = true
  revision++
  offline = true
  plan = initial()
  await page.goto(web+'/xiaoju')
  await page.locator('.hero .card').filter({ hasText:'录入员工档案' }).click()
  check('离线仅展示本地档案功能，未开放联网', !await button('联网搜索').count() && await page.locator('.hero .card').count() === 1)
  await button('发送需求').click()
  await review.waitFor()
  conflict = true
  const beforeCount = writes.length
  await button('确认写入', review).click()
  await review.getByRole('alert').waitFor()
  check('版本冲突时不重放旧版本', await button('读取最新清单', review).isVisible() && writes.length === beforeCount)
  conflict = false
  plan = { ...initial(), rows: [base, { ...base, row:3, action:'error', errors:['同一员工重复'] }], error_count:1 }
  await button('读取最新清单',review).click()
  await button('移除本行',review).last().click()
  await review.getByText('待修正 1').waitFor({ state:'detached' })
  check('重复行可以移除并再次核对，未经确认未写入', await review.locator('.entry').count() === 1 && writes.length === beforeCount)
  plan = { ...initial(), expires_at:Math.floor(Date.now()/1000)-1 }
  await page.reload()
  await review.getByText('已过期', { exact:true }).waitFor()
  check('过期时隐藏明细和确认入口', !await button('确认写入', review).count() && !(await review.innerText()).includes('演示员工'))
  offline = false
  multi = true
  await page.goto(web+'/xiaoju/'+sid)
  await page.reload()
  const cards = page.locator('.business-action')
  await cards.nth(1).waitFor()
  check('同时展示两项业务及去向、数量和影响', await cards.count() === 2 && (await cards.first().innerText()).includes('项目台账') && (await cards.last().innerText()).includes('影响'))
  await button('确认执行',cards.first()).click()
  await cards.first().getByText('已执行').waitFor()
  check('一项确认后另一项仍独立等待确认', await button('确认执行',cards.last()).isEnabled() && actions[1].state === 'pending')
  check('档案字段未放入本地存储', !await page.evaluate(()=>JSON.stringify(localStorage).includes('演示员工')))
  check('无浏览器脚本错误', !errors.length)
} catch (e) {
  console.error(errors)
  await snap('failure')
  throw e
} finally { await browser.close() }
