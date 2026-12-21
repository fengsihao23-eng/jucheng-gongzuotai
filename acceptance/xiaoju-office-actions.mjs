// 只在本机隔离测试站创建合成任务，真实模型仅在 RUN_ACTION=1 时参与。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'

const base = process.env.WEB || 'http://127.0.0.1:15185'
const out = process.env.OUT || '/tmp/jucheng-office-view'
const samples = process.env.SAMPLES
fs.mkdirSync(out, { recursive: true })
assert.equal(new URL(base).hostname, '127.0.0.1')
assert.equal((await (await fetch(base + '/health')).json()).env, 'test')
let token
async function api(route, body) {
  const r = await fetch(base + '/api/v1' + route, {
    method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: 'Bearer ' + token } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  })
  const value = await r.json()
  assert.equal(value.code, 0, value.message)
  return value.data
}
const user = await api('/auth/login', { username: 'admin', password: process.env.DEMO_PASSWORD || 'Jc@2026' })
token = user.token
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const ctx = await browser.newContext({ viewport: { width: 1480, height: 1010 }, locale: 'zh-CN', timezoneId: 'Asia/Shanghai', permissions: ['clipboard-read','clipboard-write'] })
await ctx.addInitScript(t => { if (location.hostname === '127.0.0.1') localStorage.setItem('jc_token', t) }, token)
const errors = []
const page = await ctx.newPage()
page.on('pageerror', e => { errors.push(e.message); console.error(e.message) })
page.setDefaultTimeout(30000)
const button = name => page.getByRole('button', { name, exact: true })
const shot = name => page.screenshot({ path: path.join(out, name + '.png'), animations: 'disabled' })
const check = (test, name) => { assert.ok(test, name); console.log('PASS', name) }
const visiblePage = async n => {
  await page.locator('.office:not([aria-busy=true]) .scroll-page img[alt$="第 ' + n + ' 页"]').waitFor()
  await page.locator('.office .scroll-page img').evaluate(el => el.decode())
}
try {
  await page.goto(base + '/xiaoju')
  await page.locator('.hero .card').first().waitFor()
  if (samples) {
    const names = ['report.docx', 'slides.pptx']
    if (fs.existsSync(path.join(samples, 'legacy/report.doc'))) names.push('legacy/report.doc', 'legacy/slides.ppt')
    await page.locator('input[type=file][accept*=".xlsx"]').setInputFiles(names.map(name => path.join(samples, name)))
    for (const filename of names) {
      const word = filename.includes('report.')
      await button('预览 ' + path.basename(filename)).click()
      await visiblePage(1)
      const dimensions = await page.locator('.office .scroll-page img').evaluate(el => [el.naturalWidth,el.naturalHeight])
      check(Math.max(...dimensions) >= 2400 && (dimensions[1] > dimensions[0]) === word, filename + ' 高分辨率原始纵横比')
      if (filename.endsWith('x')) {
        check(await page.locator('.strip button').count() === (word ? 2 : 3), filename + ' 显示全部缩略图')
        await shot(word ? 'word' : 'slides')
        await button('全屏预览').click()
        await page.waitForTimeout(200)
        await shot(word ? 'word-full' : 'slides-full')
        await button('放大').click()
        check(await button('125%').isVisible(), '缩放比例生效')
        await button('125%').click()
        await button('转到第 2 页').click()
        await visiblePage(2)
        await button('复制本页文字').click()
        const copied = await page.evaluate(() => navigator.clipboard.readText())
        check(copied.includes(word ? '复核建议' : '隐藏页'), '可从当前页读取文字，含隐藏幻灯片')
        await page.getByLabel('页码', { exact: true }).fill('1')
        await page.getByLabel('页码', { exact: true }).press('Enter')
        await visiblePage(1)
        await page.locator('.scroll-page').press('ArrowRight')
        await visiblePage(2)
        await button('退出全屏').click()
        await button('问小聚').click()
        check((await page.getByLabel('向小聚描述需求').inputValue()).includes('第 2 页'), '追问引用实际页码')
        await button('取消引用').click()
      }
      await button('关闭预览').click()
    }
    await page.setViewportSize({ width: 375, height: 812 })
    await button('预览 slides.pptx').click()
    await visiblePage(1)
    await button('下一页').click()
    await visiblePage(2)
    await button('下一页').click()
    await visiblePage(3)
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), '手机端翻页与宽度')
    await shot('slides-mobile')
    await button('关闭预览').click()
    await page.setViewportSize({ width: 1480, height: 1010 })
    await page.reload()
    await page.locator('.hero .card').first().waitFor()
  }
  if (process.env.RUN_ACTION === '1') {
    const owner_id = user.profile.id
    const project = (await api('/operations')).items.find(p => p.name === '一键报警') || await api('/operations', { name: '一键报警', owner_id })
    const task = (await api('/operations/tasks?project_id=' + project.id)).items.find(t => t.title === '移动欠费催收落地') ||
      await api('/operations/' + project.id + '/tasks', { owner_id, title: '移动欠费催收落地', due_date: process.env.CASE_DUE_DATE || '2026-12-10' })
    const read = () => api('/operations/tasks/' + task.id)
    const before = await read()
    const chain = process.env.RUN_CHAIN === '1'
    const initial = chain
      ? '先给运营项目一键报警下的移动催费任务填写一条反馈，内容只写“测试”。等我在卡片上修改并确认后，再把最终反馈内容和下一步生成可下载的 Word 纪要，保留全部反馈原文和测试编号。'
      : '帮我在运营项目，一键报警里面的移动催费。填写一个反馈，写测试。看看你能不能做到'
    await page.getByLabel('向小聚描述需求').fill(initial)
    await button('发送需求').click()
    const card = page.locator('.business-action.pending')
    await card.waitFor({ timeout: 105000 })
    await page.locator('.turn.ai .business-action.pending textarea').first().waitFor()
    await page.locator('.turn.ai .execution-card[data-task-state=awaiting_confirmation]').waitFor()
    check((await card.innerText()).includes('移动欠费催收落地') && await page.getByLabel('反馈内容', { exact: true }).inputValue() === '测试', '按名称匹配唯一任务并保留反馈原文')
    check((await read()).revision === before.revision, '准备卡片没有写入')
    if (!before.incomplete_reason) check(await button('确认执行').isDisabled(), '逾期原因未填时阻止提交')
    if (chain) check(await card.locator('.step').isVisible(), '确认卡显示后续任务')
    await shot('action')
    const content = '测试 · 人工修改 ' + Date.now().toString().slice(-6)
    await page.getByLabel('反馈内容', { exact: true }).fill(content)
    await page.getByLabel('未完成原因', { exact: true }).fill('隔离验收，等待对账回单')
    await page.getByLabel('下一步', { exact: true }).fill('核对移动回款清单')
    await button('保存修改').click()
    await button('确认执行').waitFor()
    check((await read()).revision === before.revision, '编辑只更新待确认草稿')
    await page.reload()
    await card.waitFor()
    check(await page.getByLabel('反馈内容', { exact: true }).inputValue() === content, '刷新保留人工修改')
    await shot('action-edited')
    const confirmed = page.waitForResponse(r => r.url().endsWith('/confirm') && r.request().method() === 'POST')
    await button('确认执行').click()
    const decision = (await (await confirmed).json()).data
    if (chain) {
      check(!!decision.next_task && decision.next_task.state !== 'failed', '服务器已接手后续任务')
      await page.goto('about:blank')
      const readTask = () => api('/assistant/tasks/' + decision.next_task.id)
      const end = Date.now() + 110000
      while (Date.now() < end && ['queued', 'running'].includes((await readTask()).state)) await page.waitForTimeout(1000)
      check((await readTask()).state === 'succeeded', '关闭页面后服务端仍完成后续任务')
      await page.goto(base + '/xiaoju/' + decision.next_task.session_id)
    }
    await page.locator('.business-action.executed .verified').waitFor()
    const final = await read()
    check(final.revision === before.revision + 1 && final.updates[0].content.includes(content) && final.next_step === '核对移动回款清单', '确认后回读真实任务，写入一次且采用修改稿')
    if (chain) {
      const doc = page.locator('.turn.ai .open-file').filter({ hasText: '.docx' }).last()
      await doc.waitFor({ timeout: 110000 })
      await doc.click()
      await visiblePage(1)
      await button('复制本页文字').click()
      const word = await page.evaluate(() => navigator.clipboard.readText())
      check(word.includes(content.slice(-6)) && word.includes('核对移动回款清单'), '后续文稿来自人工确认后的反馈')
      check((await read()).revision === final.revision, '后续任务不会再次写入反馈')
      await shot('chain-word')
      await button('关闭预览').click()
    }
    await page.reload()
    await page.locator('.business-action.executed .verified').waitFor()
    check((await page.locator('.business-action.executed').innerText()).includes(content), '回执和原任务链接可恢复')
    await shot('action-done')
  }
  check(errors.length === 0, '浏览器没有脚本错误')
} catch (e) {
  await shot('failure')
  throw e
} finally { await browser.close() }
