// 本地前端验收。拦截所有业务请求，无需启动 API 或登录实际账号。
import assert from 'node:assert/strict'
import { chromium, webkit } from 'playwright'
import { MENU_GROUPS } from '../frontend/src/config/menu.js'

const web = process.env.WEB || 'http://127.0.0.1:5180'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const browser = process.env.WEBKIT_PATH
  ? await webkit.launch({ executablePath: process.env.WEBKIT_PATH })
  : await chromium.launch({ channel: 'chrome', headless: true })
const errors = []
const profile = {
  id: 1, name: '陈思远', dept_name: 'AI 数据部', roles: [{ name: '平台管理员' }, { name: '知识库管理员' }],
  menus: MENU_GROUPS.flatMap(g => g.items.map(m => m.key)), is_admin: true, permission_revision: '1',
}
const projects = ['一键报警', 'OA无纸化办公', '阳光饭堂', '英语听说', '校园网络升级'].map((name, i) => ({
  id: i + 1, name, mine_pending: i < 2 ? 1 : 0, stats: { done: i, total: i + 2 },
}))
const work = {
  projects, can_manage: true, stats: { todos: 2, needs_feedback: 0, replies: 0, reviews: 2 }, recent: [],
  todos: ['确认设备巡检安排', '审核试点学校上线计划'].map((title, i) => ({
    id: i + 1, title, project_name: projects[i].name, project_id: i + 1, due_date: '2026-12-2' + (i + 3), can_review: true,
  })),
}
const portal = {
  user: { ...profile, roles: profile.roles.map(r => r.name) }, date: '2026-12-22', weekday: '二', now: '2026-12-22T10:35:00',
  cards: [
    { key: 'metric', title: '本月新增项目', type: 'metric', data: { value: 12, unit: '个' } },
    { key: 'list', title: '最新进展', type: 'list', data: {
      columns: [{ prop: 'name', label: '项目' }, { prop: 'amount', label: '金额', money: true }],
      rows: projects.map(p => ({ name: p.name, amount: '1250', to: '/operations' })),
    } },
  ],
}
const notices = {
  unread: 128, total: 128, items: Array.from({ length: 8 }, (_, i) => ({
    id: i + 1, type: 'operations_task', title: '本周运营进展与项目计划提醒', content: '请及时确认本周项目实施进展与部门下一步重点安排。'.repeat(3),
    created_at: '2026-12-21T10:00:00', link: '/operations',
  })),
}

try {
  const page = await browser.newPage({ locale: 'zh-CN', viewport: { width: 402, height: 774 }, isMobile: true, hasTouch: true })
  page.setDefaultTimeout(8000)
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()) })
  await page.addInitScript(() => localStorage.setItem('jc_token', 'local-ui-fixture'))
  await page.route('**/health', r => r.fulfill({ json: { mode: 'mock' } }))
  await page.route('**/api/v1/**', r => {
    const endpoint = new URL(r.request().url()).pathname.slice(7)
    if (endpoint === '/operation-records/ui' && /本周项目实施进展|1,250/.test(r.request().postData())) errors.push('记录正文进入操作日志')
    const data = {
      '/auth/me': profile, '/portal/cards': portal, '/portal/work': work, '/notifications': notices,
      '/operations': { items: projects, todos: work.todos }, '/cs-workbench/alarm-entry': { accessible: false },
      '/projects': { items: [] },
    }[endpoint] || { items: [] }
    return r.fulfill({ json: { code: 0, data } })
  })
  const shot = name => process.env.OUT && page.screenshot({ path: process.env.OUT + '/' + name + '.png', animations: 'disabled' })
  const checkWidth = async () => assert.ok(await page.evaluate(width =>
    document.documentElement.scrollWidth <= width && document.querySelector('.top').scrollWidth <= width,
    page.viewportSize().width), page.url())
  const trigger = page.getByRole('button', { name: /打开导航菜单/ })
  const drawer = page.getByRole('dialog', { name: '导航菜单' })
  const menu = page.getByRole('navigation', { name: '主导航' })
  const search = page.getByRole('textbox', { name: '搜索菜单' })
  const open = async () => {
    await trigger.tap()
    await menu.waitFor()
    await page.waitForFunction(() => Math.abs(document.querySelector('.side').getBoundingClientRect().left) < 0.1)
  }
  const closed = async () => {
    await drawer.waitFor({ state: 'hidden' })
    await page.waitForFunction(() => !document.body.classList.contains('el-popup-parent--hidden'))
  }
  await page.goto(web)
  await page.locator('.my-work').waitFor()
  await page.locator('.record').first().waitFor()
  await page.locator('.badge').waitFor()
  await shot('home')
  await open()
  await shot('menu')
  const links = await menu.getByRole('link').allTextContents()
  assert.equal((await menu.locator('.active').innerText()).trim(), '工作台')
  assert.equal(await drawer.getByText('模块同步管理').getAttribute('href'), '/wecom-sync/portal')
  assert.ok(await drawer.getByText('全屏小聚').isVisible())
  await search.fill('客服')
  assert.deepEqual((await menu.getByRole('link').allTextContents()).map(s => s.trim()),
    ['客服工单', '日常咨询总汇', '校付通咨询总汇', '客服绩效'])
  await search.fill('无匹配项')
  await menu.getByRole('status').waitFor()
  await search.fill('运营项目')
  await menu.getByRole('link', { name: '运营项目' }).tap()
  await closed()
  await page.waitForURL('**/operations')
  await page.locator('.project-card').first().waitFor()
  await checkWidth()
  await open()
  assert.equal(await search.inputValue(), '')
  assert.equal((await menu.locator('.active').innerText()).trim(), '运营项目')
  assert.ok(await menu.evaluate(el => el.querySelector('.active').getBoundingClientRect().bottom <= el.getBoundingClientRect().bottom))
  await menu.locator('.active').tap()
  await closed()
  await open()
  await menu.getByRole('link', { name: '工作台' }).tap()
  await closed()
  await page.locator('.my-work').waitFor()
  await Promise.all([
    page.waitForResponse('**/portal/work'), page.waitForResponse('**/portal/cards?*'),
    page.getByRole('button', { name: '刷新', exact: true }).tap(),
  ])
  await page.getByRole('button', { name: /待反馈/ }).tap()
  assert.ok(await page.getByText(/当前筛选下没有待办/).isVisible())
  await page.getByRole('button', { name: /我的待办/ }).tap()
  await page.getByRole('button', { name: '编辑布局' }).tap()
  await page.getByText('保存布局').waitFor()
  await checkWidth()
  await shot('edit')
  await page.getByText('取消', { exact: true }).tap()
  await page.getByText('展开其余 1 个项目').tap()
  assert.equal(await page.locator('.project-links a').count(), 5)
  await page.getByText('展开其余 2 条').tap()
  assert.equal(await page.locator('.record').count(), 5)
  await page.locator('.record').first().tap()
  await page.waitForURL('**/operations')
  await open()
  await menu.getByRole('link', { name: '项目台账' }).tap()
  await closed()
  await page.waitForURL('**/projects')
  await page.getByPlaceholder('项目名称 / 编码 / 客户').waitFor()
  await checkWidth()
  await page.getByRole('button', { name: '消息通知' }).tap()
  await page.locator('.np-more').tap()
  await page.locator('.notice').first().waitFor()
  await checkWidth()
  await page.locator('.notice').first().tap()
  await page.waitForURL('**/operations')
  await page.goto(web)

  for (const [width, height] of [[320, 568], [375, 740], [430, 932], [844, 390], [900, 650]]) {
    await page.setViewportSize({ width, height })
    await page.locator('.my-work').waitFor()
    await checkWidth()
    if (width === 320) await shot('small')
    await open()
    assert.ok(await menu.evaluate(el => el.scrollWidth <= el.clientWidth && el.clientHeight > 100))
    if (width === 320) await shot('small-menu')
    if (width === 844) await shot('landscape')
    if (width === 900) break
    if (width === 320) await page.touchscreen.tap(width - 10, height / 2)
    else if (width === 375) await page.keyboard.press('Escape')
    else await drawer.getByRole('button', { name: '关闭导航菜单' }).tap()
    await closed()
    await page.getByRole('button', { name: '消息通知' }).tap()
    const notifications = page.locator('.np')
    await notifications.locator('.np-item').first().waitFor()
    await notifications.getByText('查看全部').scrollIntoViewIfNeeded()
    const box = await notifications.boundingBox()
    assert.ok(box.x >= 0 && box.x + box.width <= width && box.y + box.height <= height, JSON.stringify(box))
    await page.getByRole('button', { name: '消息通知' }).tap()
    await notifications.waitFor({ state: 'hidden' })
  }
  await page.setViewportSize({ width: 1440, height: 940 })
  await closed()
  await menu.waitFor()
  assert.deepEqual(await menu.getByRole('link').allTextContents(), links)
  assert.equal(await trigger.count(), 0)
  await checkWidth()
  await shot('desktop')

  const hideSidebar = page.getByRole('button', { name: '隐藏侧边栏' })
  const showSidebar = page.getByRole('button', { name: '显示侧边栏' })
  const checkToggle = async button => {
    assert.equal(await button.evaluate(el => getComputedStyle(el).outlineStyle), 'none')
  }
  const mainWidth = () => page.locator('main.content').evaluate(el => el.clientWidth)
  const expandedWidth = await mainWidth()
  assert.equal(await hideSidebar.getAttribute('aria-expanded'), 'true')
  await hideSidebar.click()
  await menu.waitFor({ state: 'hidden' })
  assert.equal(await showSidebar.getAttribute('aria-expanded'), 'false')
  await checkToggle(showSidebar)
  assert.ok(await mainWidth() > expandedWidth)
  await shot('desktop-hidden')
  await page.reload()
  await showSidebar.waitFor()
  await page.setViewportSize({ width: 390, height: 770 })
  await open()
  await menu.getByRole('link', { name: '运营项目' }).tap()
  await closed()
  await page.waitForURL('**/operations')
  await page.setViewportSize({ width: 1440, height: 940 })
  await showSidebar.press('Enter')
  await menu.waitFor()
  await checkToggle(hideSidebar)
  assert.equal(await mainWidth(), expandedWidth)
  assert.equal((await menu.locator('.active').innerText()).trim(), '运营项目')
  await hideSidebar.press('Space')
  await showSidebar.waitFor()

  Object.assign(profile, { id: 2, menus: ['portal', 'competitor_projects'], general_project_team: true, is_admin: false, xiaoju_enabled: false })
  await page.goto(web)
  await hideSidebar.waitFor()
  await page.setViewportSize({ width: 390, height: 770 })
  await page.reload()
  await open()
  // 公共导航中的治理页与顶栏、抽屉里的个人助手入口分别控制。
  assert.deepEqual((await menu.getByRole('link').allTextContents()).map(s => s.trim()),
    ['工作台', '招标与在建', '一般项目', '共享会议库', '小聚治理与早报'])
  assert.equal(await page.locator('.xj-entry-group, .organizer-entry, .menu-organizer').count(), 0)
  assert.equal(await drawer.getByRole('button', { name: '全屏小聚' }).count(), 0)
  assert.deepEqual(errors, [])
  console.log('PASS 手机导航、权限、搜索、跨模块切换、待办筛选、编辑布局、通知、横屏与桌面切换、按账号记忆侧边栏')
} finally {
  await browser.close()
}
