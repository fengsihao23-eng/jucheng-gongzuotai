// 仅本地浏览器合成数据，不连接业务服务。
import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const web = process.env.WEB || 'http://127.0.0.1:15872'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/kb-library'
fs.mkdirSync(out, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1440, height: 940 }, locale: 'zh-CN' })
await ctx.addInitScript(() => localStorage.setItem('jc_token', 'synthetic-ui-only'))
const departments = [
  { code: 'HQ', name: '产品中心' }, { code: 'E', name: '东区' }, { code: 'W', name: '西区' },
  { code: 'A', name: '项目组', parent_code: 'E' }, { code: 'B', name: '项目组', parent_code: 'W' },
  { code: 'HR', name: '人力资源部' }, { code: 'Ops', name: '运营部' }, { code: 'M', name: '市场部' },
]
const tree = ['技术方案', '进度报告', '合同范本', '工作指引', '案例研究', '培训手册', '制度规范', '产品资料'].map((name, i) =>
  ({ id: i+1, name, children: i === 0 ? [{ id: 81, name: '实施方案' }] : [], reviewer_roles: [] }))
const subjects = [
  ['HQ', 0, '智慧校园综合安防技术方案', '边界管理与应急联动的设计思路及实施步骤。'],
  ['HQ', 0, '开放日现场服务保障方案', '接待与设备支持协同，保障活动现场秩序。'],
  ['HQ', 0, '数字图书馆建设方案', '以读者服务为中心，打通馆藏、检索和预约流程。'],
  ['A', 1, '校园网络改造进度周报', '本周完成网络布线，正在核对设备清单。'],
  ['B', 2, '智慧校园运维服务合同', '本合同明确双方服务范围、费用及交付条件。'],
  ['Ops', 3, '现场巡检工作指引', '设备巡检、故障排查和复核的标准步骤。'],
  ['Ops', 4, '城南中学驻点服务案例', '项目驻点的排班与需求跟进。'],
  ['HR', 5, '新员工入职手册', '入职准备、账号开通与设备申领。'],
  ['M', 2, '系统集成项目采购合同', '甲乙双方核对合同编号和供货明细后签字确认。'],
  ['M', 7, '会议预约系统产品介绍', '会议室预订、设备联动和日历同步。'],
]
const article = ['一、工作范围', '梳理现有资料与一线反馈，明确各阶段目标，安排负责人核对现场情况。', '二、实施计划',
  '项目启动前，整理现有设备台账和使用要求，核对场地布局与进度要求。', '三、持续跟踪', '各团队根据执行情况更新清单，定期复核并确认交付结果。'].join('\n')
const docs = Array.from({ length: 30 }, (_, i) => {
  const [department_code, cat, name, summary] = subjects[i % subjects.length]
  const title = name + (i >= subjects.length ? ' · 第' + (Math.floor(i / subjects.length) + 1) + '期' : '')
  const preview = title + '\n' + article
  return { id: i+1, title, preview, summary, department_code, department_name: departments.find(d => d.code === department_code).name,
    visibility: 'dept', visible_depts: [department_code], visible_roles: [], tags: ['校园'], category: tree[cat].name, subcategory: cat ? '' : '实施方案',
    source: 'editor', uploader: '文档组', version: 'v1', revision: 'R-' + (i+1), status: 'published', status_name: '已发布', can_write: i !== 4,
    updated_at: '2026-12-' + (22 - i%15), can_delete: false }
})
const detail = d => ({ ...d, content_text: d.preview, chunks: [{ id: 7, seq: 0, text: d.preview }], versions: [] })
const requests = [], writes = [], errors = []
let solo = false, conflict = false
await ctx.route('**/health', r => r.fulfill({ json: { mode: 'mock', status: 'ok' } }))
await ctx.route('**/api/v1/**', async route => {
  const req = route.request(), url = new URL(req.url()), path = url.pathname.slice(7)
  const ok = data => route.fulfill({ json: { code: 0, data } })
  const dept = url.searchParams.get('dept_code')
  const available = solo ? departments.filter(d => d.code === 'E') : departments
  const rows = docs.filter(d => available.some(x => x.code === d.department_code) && (!dept || d.department_code === dept))
  requests.push({ path, dept, query: url.searchParams })
  if (path === '/auth/me') return ok({ id: 1, name: '本地验收', dept_name: '项目部', menus: ['kb'], buttons: [], roles: [] })
  if (path === '/kb/meta') return ok({ total_docs: rows.length, can_manage: !solo, pending_review: solo ? 0 : 2, my_uploads: rows.length, departments: available })
  if (path === '/kb/tree') return ok(tree)
  if (path === '/kb/docs' && req.method() === 'GET') return ok(url.searchParams.get('scope') === 'review' ? rows.slice(0,2) : rows)
  if (/^\/kb\/docs\/\d+$/.test(path)) return ok(detail(docs.find(d => d.id === +path.split('/').at(-1))))
  if (path === '/kb/search') return ok({ items: rows.slice(0,1).map(d => ({ ...d, doc_id: d.id, chunk_id: 7, seq: 0, score: 1.8,
    snippet:'<mark>工作</mark>范围' })), terms: ['工作'], query: url.searchParams.get('q') })
  if (path === '/kb/organize') {
    const body = req.postDataJSON()
    return ok({ ...body, title: '小聚整理的标题', content_text: '整理建议正文', summary: '提炼的摘要', tags: ['整理'], category: '工作指引', subcategory: '', assisted: true })
  }
  if (path === '/kb/suggest') return ok({ source: 'llm', chars: 8, preview: '内容', title: '上传附件', category: '工作指引', tags: [] })
  if (path.startsWith('/kb/') && req.method() !== 'GET') {
    if (path === '/kb/docs') {
      writes.push({ path, payload: req.postData() })
      return ok(detail({ ...docs[0], title: '上传附件' }))
    }
    const body = req.postDataJSON()
    writes.push({ path, body })
    if (conflict) return route.fulfill({ json: { code: 40901, message: '文档版本已变化，请刷新后核对' } })
    return ok(detail({ ...docs[0], ...body, preview: body.content_text }))
  }
  return ok({ items: [], count: 0 })
})
const page = await ctx.newPage()
page.setDefaultTimeout(6000)
page.on('pageerror', e => errors.push(e.message))
const button = (name, target = page) => target.getByRole('button', { name, exact: true })
const check = (name, condition) => { assert.ok(condition, name); console.log('PASS', name) }
const snap = async name => {
  await page.waitForTimeout(410)
  await page.screenshot({ path: out + '/' + name + '.png' })
}
const mode = name => button(name + '视图').click()
const focused = page.locator('.stage .focused')
const drawer = page.locator('.el-drawer:visible')
const editor = page.locator('.kb-editor:visible')
const articleBox = editor.locator('#kb-article')
try {
  await page.goto(web + '/kb')
  await focused.waitFor()
  check('画廊直接显示文档内容和日期', (await focused.innerText()).includes('工作范围') && (await focused.innerText()).includes('2026'))
  await snap('flow')
  await mode('分组')
  await snap('strip')
  await mode('网格')
  await snap('grid')
  await mode('列表')
  await page.locator('.el-table__row').first().waitFor()
  await mode('画廊')
  for (const width of [390,320]) {
    await page.setViewportSize({ width, height: 844 })
    await snap('flow-' + width)
    check(width + 'px 顶栏头像、导航和小聚入口不换行', await page.evaluate(() =>
      ['.crumb', '.avatar', '.xj-full-btn', '.xj-copilot-btn'].every(sel => {
        const n = document.querySelector(sel)
        return n.scrollHeight <= 34 && n.scrollWidth <= n.clientWidth + 1 && n.offsetWidth >= 31
      })))
    check(width + 'px 画廊不溢出', await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth && document.querySelector('.kb-page').scrollWidth <= innerWidth))
  }
  await page.setViewportSize({ width: 1440, height: 940 })
  const titleAtFocus = () => focused.getAttribute('title')
  await focused.focus()
  await page.keyboard.press('ArrowRight')
  check('键盘切换文档且保持焦点', await titleAtFocus() === docs[3].title && await focused.evaluate(n => n === document.activeElement))
  await page.keyboard.press('Home')
  check('Home 选择首篇', await titleAtFocus() === docs[0].title)
  await page.waitForTimeout(420)
  await page.locator('.stage').hover()
  await page.mouse.wheel(0, 90)
  await page.waitForTimeout(420)
  check('鼠标滚轮聚焦下一篇', await titleAtFocus() === docs[1].title)
  const rect = await focused.boundingBox()
  await page.mouse.move(rect.x+rect.width*.72, rect.y+rect.height*.6)
  await page.mouse.down()
  await page.mouse.move(rect.x+rect.width*.72-155, rect.y+rect.height*.6, { steps: 6 })
  await page.mouse.up()
  await page.waitForTimeout(420)
  check('拖动卡片不误开详情', await titleAtFocus() === docs[2].title && !await drawer.isVisible())
  await page.locator('.stage .cover[title="' + docs[1].title + '"]').click()
  check('点击旁边的卡片聚焦', await titleAtFocus() === docs[1].title)
  await focused.press('Enter')
  await drawer.waitFor()
  check('聚焦后可打开原文', (await drawer.innerText()).includes('工作范围'))
  await button('编辑与小聚整理', drawer).click()
  await editor.waitFor()
  await button('小聚整理', editor).click()
  await editor.locator('.compare').waitFor()
  check('逐项对比修改，未确认不写入', await editor.locator('.change').count() === 5 && writes.length === 0)
  await snap('compare')
  await editor.getByText('标题', { exact: true }).click()
  await button('采用并继续编辑', editor).click()
  check('只应用勾选的内容', await articleBox.inputValue() === '整理建议正文' && await editor.locator('input[placeholder="输入标题"]').inputValue() === docs[1].title && writes.length === 0)
  await articleBox.fill('我的人工校对内容')
  conflict = true
  await button('确认保存', editor).click()
  await editor.getByRole('alert').waitFor()
  check('版本冲突仍保留人工草稿', await articleBox.inputValue() === '我的人工校对内容' && (await editor.innerText()).includes('版本已变化'))
  conflict = false
  await button('确认保存', editor).click()
  await editor.waitFor({ state: 'hidden' })
  check('编辑使用原始版本且保存人工修改', writes.at(-1).path === '/kb/entries/2' && writes.at(-1).body.expected_revision === 'R-2' && writes.at(-1).body.content_text === '我的人工校对内容')
  await page.keyboard.press('Escape')
  await drawer.waitFor({ state: 'hidden' })
  await mode('分组')
  await button('向右浏览').click()
  await page.waitForTimeout(540)
  check('密集分组可横向滚动', await page.locator('.strip').evaluate(n => n.scrollLeft > 0))
  await page.locator('.group-name').first().click()
  await page.locator('.grid .cover').first().waitFor()
  check('点选分组只展示相应部门及分类', await page.locator('.grid .cover').count() === 9 && requests.findLast(r => r.path === '/kb/docs').dept === 'HQ')
  await button('西区 / 项目组 3').click()
  await page.locator('.grid .cover').first().waitFor()
  check('同名部门按编码隔离', requests.findLast(r => r.path === '/kb/docs').dept === 'B' && await page.locator('.grid .cover').count() === 3)
  check('按部门筛选后保留全站总数，分类计数按部门过滤', (await page.locator('.total').innerText()).includes('30') &&
    (await page.locator('.rail').last().locator('button').first().innerText()).includes('3'))
  await page.getByLabel('检索知识库').fill('运维')
  check('实时筛选标题', await page.locator('.grid .cover').count() === 3)
  await page.getByLabel('检索知识库').fill('工作')
  await page.getByLabel('检索知识库').press('Enter')
  await page.locator('.hit mark').waitFor()
  check('全文检索限定部门', requests.findLast(r => r.path === '/kb/search').dept === 'B')
  await button('预览原文并定位').click()
  await drawer.locator('.chunk.focus').waitFor()
  check('只读文档不可改写', await button('编辑与小聚整理', drawer).count() === 0)
  await page.keyboard.press('Escape')
  await drawer.waitFor({ state: 'hidden' })
  await button('返回浏览').click()
  await button('上传文档').click()
  const upload = page.locator('.el-dialog:visible')
  await upload.locator('input[type=file]').setInputFiles({ name: '测试.txt', mimeType: 'text/plain', buffer: Buffer.from('资料') })
  await upload.locator('.kbf').waitFor()
  check('上传表单沿用当前部门，不提供跨范围选项', (await upload.innerText()).includes('西区 / 项目组') && !/全员|指定角色/.test(await upload.innerText()))
  await button('提交', upload).click()
  await drawer.waitFor()
  check('上传提交单个部门编码', writes.at(-1).payload.includes('name="visible_depts"\r\n\r\nB') && writes.at(-1).payload.includes('name="visibility"\r\n\r\ndept'))
  await page.keyboard.press('Escape')
  await drawer.waitFor({ state: 'hidden' })
  await page.getByRole('tab', { name: /待我审核/ }).click()
  await page.locator('.el-table__row').first().waitFor()
  check('审核队列不被之前的部门筛选误伤', await page.locator('.el-table__row').count() === 2 && requests.findLast(r => r.path === '/kb/docs').dept === null)
  await page.getByRole('tab', { name: /我上传的/ }).click()
  await page.locator('.el-table__row').nth(29).waitFor()
  check('我上传的保留原先的文档范围', requests.findLast(r => r.path === '/kb/docs').query.get('scope') === 'mine')
  await page.getByRole('tab', { name: '分类管理' }).click()
  check('分类管理功能保留', await button('新增一级分类').isVisible())
  solo = true
  await page.setViewportSize({ width: 320, height: 760 })
  await page.goto(web + '/kb?fresh=1')
  await page.reload()
  await page.locator('.no-docs').waitFor()
  await snap('empty')
  check('单部门空库可直接上传和创建', await button('上传第一篇').isVisible() && await page.locator('.rail').first().locator('button').count() === 2)
  await button('新建知识', page.locator('.no-docs')).click()
  await editor.getByLabel('小聚整理要求').fill('起草设备交接流程')
  const before = writes.length
  await button('小聚起草', editor).click()
  await editor.locator('.compare').waitFor()
  check('空正文也能生成可核对的建议', before === writes.length && (await editor.innerText()).includes('整理建议正文'))
  await button('采用并继续编辑', editor).click()
  await articleBox.fill('我确认的正文')
  await snap('draft-320')
  check('窄屏编辑区无横向溢出', await editor.evaluate(n => n.scrollWidth <= n.clientWidth + 1 && n.getBoundingClientRect().right <= innerWidth+1))
  await button('确认保存', editor).click()
  await drawer.waitFor()
  check('新文档使用本部门且匹配人工确认内容', writes.at(-1).path === '/kb/entries' && writes.at(-1).body.department_code === 'E' && writes.at(-1).body.content_text === '我确认的正文' && !('expected_revision' in writes.at(-1).body))
  check('没有未处理的脚本错误', !errors.length)
} catch (err) {
  console.error(errors)
  await snap('failure')
  throw err
} finally { await browser.close() }
