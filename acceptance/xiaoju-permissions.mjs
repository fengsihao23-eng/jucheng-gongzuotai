// 本地界面夹具。所有后端请求都被接管，不连接业务系统。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15226'
assert.equal(new URL(web).hostname, '127.0.0.1')
const out = process.env.OUT || '/tmp/xiaoju-permissions'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const errors = []
let count = 0, actions = 0
function check(condition, label) { assert.ok(condition, label); console.log('PASS', label); count++ }
const ops = ['contracts.signing', 'collections.collection_board', 'reports.profit', 'operations.operation_digest',
  'operations.operation_tasks', 'operations.income_board', 'service.tickets', 'market.board', 'projects.list_projects',
  'notify.my_notifications', 'notify.my_expenses', 'notify.my_approvals']
async function fixture({ width = 1300, menus = [], operations = ops, profile = {}, from = '/', drawer = false, blocked = false } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: width < 500 ? 740 : 940 }, locale: 'zh-CN', reducedMotion: 'reduce' })
  await ctx.addInitScript(() => localStorage.setItem('jc_token', 'synthetic-ui-only'))
  let empty = false, revision = 1, state = 'normal'
  const card = { id: 'a'.repeat(32), state: 'awaiting_confirmation', message: '请核对原权限对应的任务', business_actions: [
    { id: 'b'.repeat(32), title: '提交任务进展反馈', operation_id: 'operations.operation_feedback', state: 'pending',
      request: { body: { content: '原权限测试反馈' } }, fields: [{ key: 'content', type: 'textarea', label: '反馈内容', required: true }],
      expires_at: Date.now()/1000 + 1800 },
  ] }
  await ctx.route('**/health', r => r.fulfill({ json: { status: 'ok', mode: 'mock' } }))
  await ctx.route('**/api/v1/**', async r => {
    const url = new URL(r.request().url())
    const endpoint = url.pathname.slice(7)
    const ok = data => r.fulfill({ json: { code: 0, data } })
    if (endpoint === '/auth/me') return ok({ id: 1, name: '测试同事', buttons: [], ...profile,
      menus: state === 'starter' ? ['imports'] : state === 'staff' ? ['portal'] : menus,
      permission_revision: 'test-' + revision, starter_access: state === 'starter', workbench_enabled: state !== 'disabled' })
    if (endpoint === '/assistant/catalog') return ok({
      business_operations: state === 'staff' ? ['notify.my_notifications'] : operations, connectors: [{ name: '企业微信', key: 'wecom', can_configure: false, state_label: '演示模式' }],
      runtime: { available: true, model: '本地模型', thinking: 'high' },
      access: { roles: ['普通员工', '资料专员'], scope_label: '本人', project_scope: '仅参与的项目', feedback_reason: blocked ? '当前账号未开通运营任务反馈。' : '' },
    })
    if (endpoint === '/assistant/sessions' || endpoint === '/assistant/tasks') {
      if (r.request().method() !== 'GET') actions++
      return ok(state === 'card' && endpoint === '/assistant/tasks' ? [card] : [])
    }
    if (endpoint === '/assistant/business/capabilities') {
      const q = url.searchParams.get('query') || ''
      const noRows = empty || q === '无结果'
      const area = '运营项目与重点任务'
      const operation = { operation_id: 'operations.operation_tasks', title: area + ' · 查询重点任务', area, effect: 'query' }
      const areas = [{ area, key: 'operations', page: '/operations' }]
      const operations = [operation, ...Array.from({ length: 20 }, (_, i) => ({
        operation_id: 'entry-' + i, title: '查询当前项目的进展和需要核对的进度记录与计划完成日期 ' + (i + 1), area, effect: 'query',
      }))]
      if (q === '延迟') {
        await new Promise(resolve => setTimeout(resolve, 340))
        operation.title = '过期请求'
      }
      return ok({ areas: empty ? [] : areas, total_matches: noRows ? 0 : operations.length, operations: noRows ? [] : operations })
    }
    return ok({ items: [], count: 0 })
  })
  const page = await ctx.newPage()
  page.on('pageerror', e => errors.push(e.message))
  page.setDefaultTimeout(7000)
  await page.goto(web + (drawer ? '/account' : '/xiaoju?from=' + encodeURIComponent(from)))
  if (drawer) await page.locator('.xj-copilot-btn').click()
  await page.locator(drawer ? '.dr-chip' : '.hero .card').first().waitFor()
  return {
    page, ctx, empty: () => { empty = true },
    refresh: async next => {
      state = next
      revision++
      await page.evaluate(() => window.dispatchEvent(new CustomEvent('permissions-saved', { detail: { userId: 1 } })))
    },
    titles: () => page.locator(drawer ? '.dr-chip' : '.hero .card b').allTextContents(),
  }
}
try {
  for (const [opts, shown, hidden, label] of [
    [{ menus: ['contracts'] }, '签约分析', /回款|经营分析|项目利润/, '仅签约权限不推荐回款或利润'],
    [{ menus: ['collections'] }, '回款分析', /签约|经营分析/, '仅回款权限不推荐合同'],
    [{ menus: ['contracts', 'collections'] }, '经营分析', /项目利润/, '两个已授权模块可组合分析'],
    [{ menus: ['contracts', 'collections'], operations: ['collections.collection_board'] }, '回款分析', /签约|经营分析/, '有菜单但缺少操作时不推荐跨模块查询'],
    [{ menus: [], profile: { general_project_team: true } }, '一般项目周报', /重点项目|项目台账/, '一般项目成员按本人团队获得入口'],
    [{ menus: [], profile: { key_project_team: true } }, '重点项目周报', /一般项目|项目台账/, '重点项目成员按本人团队获得入口'],
    [{ menus: [], profile: { ledger_project_team: true } }, '项目台账', /重点项目|一般项目/, '项目台账成员按本人团队获得入口'],
    [{ menus: ['operations'], profile: { sections: { operations: ['income'] } } }, '校园营收趋势图', /梳理待办|运营周报/, '只有收入分区时不推荐运营任务或周报'],
    [{ menus: ['operations'], profile: { sections: { operations: ['tasks'] } } }, '梳理待办', /校园营收|运营周报/, '只有任务分区时不推荐收入或周报'],
    [{ menus: [], operations: [] }, '分析文件', /运营|报销|签约|回款|客服|通知/, '空业务权限仍可使用文件和文稿'],
  ]) {
    const f = await fixture(opts)
    const titles = await f.titles()
    check(titles.includes(shown) && !hidden.test(titles.join()), label)
    await f.ctx.close()
  }
  for (const width of [1300, 390, 320]) {
    const { page, ctx, empty } = await fixture({ width, menus: ['operations'], from: '/operations/17', blocked: true })
    check(await page.locator('.connector-tile').innerText().then(s => s.includes('查看说明')), '普通账号的接入入口标明查看说明')
    const open = page.getByRole('button', { name: '能办什么', exact: true })
    await open.click()
    const dialog = page.getByRole('dialog', { name: '小聚能办什么' })
    const first = dialog.getByRole('button', { name: /查询重点任务/ })
    await dialog.locator('.hint').waitFor()
    await first.waitFor()
    await dialog.locator('.el-loading-mask').waitFor({ state: 'hidden' })
    check(await dialog.getByLabel('当前账号权限').innerText().then(s => /普通员工、资料专员/.test(s) && s.includes('本人') && s.includes('仅参与的项目')), '显示角色与默认范围 ' + width)
    check(await dialog.locator('.hint').innerText().then(s => s.includes('未开通运营任务反馈')), '说明业务限制 ' + width)
    check(await dialog.evaluate(el => [el, ...el.querySelectorAll('.filters,.options,.operation,.scope')].every(n => n.scrollWidth <= n.clientWidth + 1) && el.getBoundingClientRect().height <= innerHeight), '弹窗不溢出 ' + width)
    await page.screenshot({ path: path.join(out, 'scope-' + width + '.png'), animations: 'disabled' })
    const search = dialog.getByRole('textbox', { name: '搜索可办事项' })
    await search.fill('延迟')
    check(await first.count() === 0, '检索时移除原操作 ' + width)
    await page.waitForTimeout(230)
    await search.fill('无结果')
    const reset = dialog.getByRole('button', { name: '查看全部可办事项' })
    await reset.waitFor()
    await page.waitForTimeout(330)
    check(await reset.isVisible() && !await dialog.getByText('过期请求').count(), '不接受迟到的查询结果 ' + width)
    await reset.click()
    await first.click()
    check((await page.getByLabel('向小聚描述需求').inputValue()).includes('查询重点任务') && !actions, '可办事项仅进入草稿 ' + width)
    await dialog.waitFor({ state: 'hidden' })
    empty()
    await open.click()
    await dialog.getByText(/当前账号暂无可办事项/).waitFor()
    check(await first.count() === 0, '重新打开不沿用旧授权 ' + width)
    await ctx.close()
  }
  const drawer = await fixture({ width: 320, drawer: true, menus: ['portal'] })
  check(!(await drawer.titles()).join().match(/经营|利润|支出|回款/), '工作台抽屉不向普通员工推荐经营支出')
  await drawer.page.locator('.dr-chip').first().click()
  check((await drawer.page.locator('.dr-shell textarea').inputValue()).includes('未读通知') && !actions, '抽屉快捷操作先填写草稿')
  await drawer.page.getByRole('button', { name: '能办什么', exact: true }).click()
  await drawer.page.getByRole('button', { name: /查询重点任务/ }).click()
  const text = await drawer.page.locator('.dr-shell textarea').inputValue()
  check(!actions && text.includes('未读通知') && text.includes('查询重点任务'), '抽屉可办事项保留原草稿，不直接发送')
  await drawer.ctx.close()
  for (const compact of [false, true]) {
    const f = await fixture({ menus: ['portal', 'operations'], drawer: compact, from: '/operations' })
    const { page, refresh } = f
    const name = compact ? '抽屉' : '全屏'
    const access = page.getByRole('button', { name: '能办什么', exact: true })
    const dialog = page.getByRole('dialog', { name: '小聚能办什么' })
    const card = page.getByLabel('业务操作确认单')
    const editor = page.getByLabel('反馈内容')
    await access.click()
    await dialog.getByRole('button', { name: /查询重点任务/ }).waitFor()
    await refresh('card')
    await card.waitFor()
    check(!await dialog.count(), name + '同账号权限变化后关闭旧目录')
    await editor.fill('旧权限未提交草稿')
    await refresh('staff')
    await page.locator(compact ? '.dr-chip' : '.hero .card').first().waitFor()
    check(!await card.count() && !await editor.count() && !(await f.titles()).includes('梳理待办'), name + '降权后清除旧卡和未提交草稿并重算推荐')
    await refresh('card')
    await card.waitFor()
    check(await editor.inputValue() === '原权限测试反馈', name + '恢复权限重新读取卡片，不恢复旧草稿')
    await refresh('starter')
    await page.locator(compact ? '.dr-chip' : '.hero .card').first().waitFor()
    check(!await card.count() && await access.isVisible() && !(await f.titles()).includes('梳理待办'), name + '启用的基础账号保留小聚，不增加运营入口')
    await refresh('disabled')
    if (compact) await page.locator('.xj-entry-group').waitFor({ state: 'detached' })
    else await page.waitForURL(web + '/403')
    check(!await card.count() && !await access.count() && !await page.locator('.dr-shell,.xj-entry-group,.xj').count() && !actions, name + '失去入口权限后移除对话与确认单，未执行写入')
    await f.ctx.close()
  }
  assert.deepEqual(errors, [])
  console.log('PASS', count, 'checks')
} finally {
  await browser.close()
}
