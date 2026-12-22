// 本地替身服务，所有来源只检查链接属性，不访问外部网站。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import { chromium } from 'playwright'

const web = process.env.WEB || 'http://127.0.0.1:15872'
assert.ok(['127.0.0.1', 'localhost'].includes(new URL(web).hostname))
const out = process.env.OUT || '/tmp/xiaoju-independent'
fs.mkdirSync(out, { recursive: true })
const sid = 'c'.repeat(32), tid = 'a'.repeat(32)
const sources = ['参考资料一', '公开统计表', '跨页'.repeat(60)].map((title, i) => ({
  title, url: 'https://example.com/data/' + i, snippet: '摘要 <b>原样显示</b>', source: '合成来源', published_at: '2026-12-22T09:13:00Z',
})).concat(['https://example.com/data/0', '/kb', 'javascript:void(0)', 'https://127.0.0.1', 'https://x:y@example.com'].map(url => ({ url })))
const task = { id: tid, session_id: sid, state: 'succeeded', steps: [], message: '已核对公开资料 [1]', web_sources: sources }
const errors = [], posted = []
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ locale: 'zh-CN', reducedMotion: 'reduce' })
await ctx.addInitScript(() => localStorage.setItem('jc_token', 'synthetic-ui-only'))
await ctx.route('**/health', r => r.fulfill({ json: { status: 'ok', mode: 'mock' } }))
await ctx.route('**/api/v1/**', r => {
  const endpoint = new URL(r.request().url()).pathname.slice(7)
  const ok = data => r.fulfill({ json: { code: 0, data } })
  if (endpoint === '/auth/me') return ok({ id: 1, name: '本地验收', menus: [], buttons: [] })
  if (endpoint === '/assistant/catalog') return ok({ connectors: [], runtime: { available: true, model: '本地模型'.repeat(6) } })
  if (endpoint === '/assistant/sessions') return ok(posted.length ? [{ id: sid, title: '查资料' }] : [])
  if (endpoint === '/assistant/sessions/' + sid) return ok({ id: sid, messages: [
    { role: 'user', text: '查资料' }, { role: 'assistant', text: task.message, web_sources: sources },
  ] })
  if (endpoint === '/assistant/tasks' && r.request().method() === 'POST') {
    posted.push(r.request().postDataJSON())
    return ok(task)
  }
  if (endpoint === '/assistant/tasks/' + tid) return ok(task)
  if (endpoint === '/assistant/tasks') return ok([])
  return ok({ items: [], count: 0 })
})
const page = await ctx.newPage()
page.on('pageerror', e => errors.push(e.message))
page.setDefaultTimeout(6500)
const button = name => (name === '查资料' ? page.locator('.independent-actions') : page).getByRole('button', { name, exact: true })
const input = page.getByLabel('向小聚描述需求')
const check = (name, condition) => { assert.ok(condition, name); console.log('PASS', name) }
const business = () => button('公司业务').getAttribute('aria-pressed').then(v => v === 'true')
const enabled = () => button('联网搜索').getAttribute('aria-pressed').then(v => v === 'true')
const fits = () => page.locator('.independent-actions,.bar,.web-sources,.search-note').evaluateAll(nodes =>
  nodes.length && nodes.every(n => n.clientWidth >= n.scrollWidth - 1 && n.getBoundingClientRect().right <= innerWidth + 1))
try {
  for (const [width, drawer] of [[1370, false], [390, false], [320, true]]) {
    const label = width + (drawer ? ' 抽屉 ' : ' 全屏 ')
    const count = posted.length
    await page.setViewportSize({ width, height: width === 320 ? 740 : 920 })
    await page.goto(web + (drawer ? '/account' : '/xiaoju'))
    if (drawer) await page.locator('.xj-copilot-btn').click()
    await button('处理文件').waitFor()
    if (drawer) await page.waitForFunction(() => document.querySelector('.dr-shell')?.getBoundingClientRect().right <= innerWidth + 1)
    check(label + '联网默认关闭，保留附件和语音', !await enabled() && !await business() && await button('添加文件').isVisible() && await page.locator('.voice-btn').isVisible())
    await button('查资料').press('Enter')
    await page.locator('.search-note').waitFor()
    check(label + '快捷键填入检索草稿并聚焦，隐私提示无溢出', await enabled() && (await input.inputValue()).endsWith('主题：') && await input.evaluate(n => n === document.activeElement) && await fits())
    await page.keyboard.insertText('校园节能')
    await button('公司业务').click()
    check(label + '两开关可同时开启且提示主题分开写', await enabled() && await business() && (await page.locator('.search-note').innerText()).includes('联网主题') && await fits())
    await button('联网搜索').click()
    check(label + '关闭联网仍保留公司业务', !await enabled() && await business())
    await button('做方案').click()
    check(label + '切换方案保留主题并关闭联网', !await enabled() && !await business() && (await input.inputValue()).endsWith('主题：校园节能'))
    await button('处理文件').click()
    check(label + '切换文件保留内容', !await enabled() && (await input.inputValue()).endsWith('校园节能'))
    await button('查资料').click()
    check(label + '填草稿不发送', posted.length === count)
    if (drawer) {
      await button('公司业务').click()
      await button('全屏').click()
      await page.waitForURL('**/xiaoju**')
      await page.locator('.hero .search-note').waitFor()
      check(label + '切至全屏保留草稿与开关', await enabled() && await business() && (await input.inputValue()).endsWith('校园节能'))
    }
    await button('联网搜索').press('Space')
    check(label + '可仅关闭联网且不丢草稿', !await enabled() && (await input.inputValue()).endsWith('校园节能'))
    await button('联网搜索').press('Space')
    await page.locator('.hero .card').filter({ hasText: '准备会议' }).click()
    check(label + '切回原先业务卡清除联网要求并保留用户输入', !await enabled() && (await input.inputValue()).startsWith('校园节能') && !(await input.inputValue()).includes('公开资料'))
    await input.fill('校园节能')
    await button('查资料').click()
    await page.screenshot({ path: out + '/' + width + '-draft.png' })
    await button('发送需求').click()
    await page.locator('.web-sources').first().waitFor()
    check(label + '发送一次，成功后重置开关', posted.length === count + 1 && posted.at(-1).web_search === true && posted.at(-1).business_enabled === false && !await enabled())
    const card = page.locator('.web-sources')
    check(label + '来源精简展示', await card.locator('a').count() === 2)
    await card.locator('button').press('Space')
    check(label + '过滤本地、重复及异常链接，保留安全外链', await card.locator('a').count() === 3 &&
      await card.locator('a').evaluateAll(links => links.every(a => a.hostname === 'example.com' && a.target === '_blank' && a.rel.includes('noreferrer') && a.rel.includes('noopener'))))
    check(label + '摘要转义、带日期、长标题不溢出', (await card.innerText()).includes('<b>原样显示</b>') && (await card.innerText()).includes('2026-12-22') && await fits())
    await page.screenshot({ path: out + '/' + width + '-reply.png' })
    await page.goto(web + '/xiaoju/' + sid)
    await card.waitFor()
    check(label + '历史消息可独立恢复来源', await card.locator('a').count() === 2 && !await enabled())
    await input.fill('把以上内容整理成方案')
    await Promise.all([page.waitForResponse(r => r.url().endsWith('/assistant/tasks') && r.request().method() === 'POST'), input.press('Enter')])
    check(label + '下条消息不继承联网', posted.length === count + 2 && posted.at(-1).web_search === false && posted.at(-1).business_enabled === false)
  }
  for (const [online, internal] of [[false, false],[false, true],[true, false],[true, true]]) {
    await page.setViewportSize({ width: online ? 320 : 1280, height: 824 })
    await page.goto(web + '/xiaoju?from=%2Foperations%2F31')
    if (online) await button('联网搜索').click()
    if (internal) await button('公司业务').click()
    await input.fill(online && internal ? '联网主题：节能政策\n结合我的运营项目制定计划' : '核对当前主题')
    await button('发送需求').click()
    await page.locator('.web-sources').first().waitFor()
    const sent = posted.at(-1)
    check('本轮传递两个布尔开关 ' + [online, internal].join('/'), sent.web_search === online && sent.business_enabled === internal &&
      (internal || sent.current_page === '' && !sent.context.length && !sent.history.length) && !await enabled() && !await business())
  }
  await page.setViewportSize({ width: 1380, height: 890 })
  await page.goto(web + '/xiaoju/' + sid)
  await page.locator('.web-sources').waitFor()
  await button('公司业务').click()
  await input.fill('仅这条草稿开启公司业务')
  await page.locator('.new').click()
  await button('处理文件').waitFor()
  check('新会话不会继承已有草稿的业务权限请求', !await enabled() && !await business() && !await input.inputValue())
  await page.locator('.ct[title="查资料"]').click()
  await page.locator('.web-sources').waitFor()
  check('重新打开草稿恢复本轮选择', !await enabled() && await business() && (await input.inputValue()).startsWith('仅这条'))
  check('无浏览器脚本错误', !errors.length)
} finally { await browser.close() }
