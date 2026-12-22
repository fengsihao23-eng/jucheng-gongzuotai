import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { API, WEB, loginPage, save, shot, step } from './lib.mjs'

const health = await fetch(API + '/module-sync-fixture').then(r => r.json())
assert.equal(health.fixture, 'module_sync_synthetic')
const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true })
let desktop
const sourceTitle = '项目回款跟踪表 · 验收样例'

try {
  await step('module-entry', '从回款页面进入企业微信同步', async () => {
    desktop = await loginPage(browser, 'admin')
    await desktop.goto(WEB + '/collections')
    await desktop.locator('.top .me').click()
    await desktop.getByText('模块同步管理', { exact:true }).click()
    await desktop.waitForURL('**/wecom-sync/collections')
    await desktop.getByText('暂无已接入的资料').waitFor()
  })
  await step('source-mapping', '搜索实际子表并以 AI 辅助映射同步编号及合同号', async () => {
    await desktop.getByRole('button', { name: '绑定资料', exact: true }).click()
    await desktop.getByRole('button', { name: '搜索', exact: true }).click()
    await desktop.getByText('企业微信返回 1 项可接入资料', { exact: false }).waitFor()
    assert.equal(await desktop.getByRole('link', { name: '打开企微原文件 ' + sourceTitle }).getAttribute('href'),
      'https://doc.weixin.qq.com/sheet/acceptance')
    await desktop.getByRole('button', { name: sourceTitle + ' 在线表格' }).click()
    await desktop.getByRole('button', { name: '交给小聚分析' }).click()
    await desktop.getByText('草案待核对', { exact: true }).waitFor()
    await desktop.getByText('核对全量数据与关联', { exact: true }).waitFor()
    await shot(desktop, '01-小聚导入任务')
    await desktop.getByRole('button', { name: '取消', exact: true }).click()
    await desktop.getByRole('button', { name: '绑定资料', exact: true }).click()
    await desktop.getByText('草案待核对', { exact: true }).waitFor()
    await desktop.getByRole('button', { name: '应用草案，继续核对' }).click()
    await desktop.getByText('已填入小聚验证的草案', { exact: false }).waitFor()
    await shot(desktop, '01b-核对导入草案')
    await desktop.getByRole('button', { name: '绑定并读取预览', exact: true }).click()
    await desktop.getByRole('button', { name: '确认发布', exact: true }).waitFor({ timeout: 15000 })
  })
  await step('pending', '重复编号和未知合同进入待核对', async () => {
    await desktop.getByText('同一标识在源表出现多次，请核对重复记录').first().waitFor()
    await desktop.getByText('合同编号未找到对应的工作台记录').waitFor()
    return shot(desktop, '02-同步预览与待核对')
  })
  await step('publish', '发布有效记录且能打开关联合同', async () => {
    await desktop.getByRole('button', { name: '确认发布', exact: true }).click()
    await desktop.getByText('最近发布', { exact: false }).waitFor({ timeout: 15000 })
    await desktop.getByRole('tab', { name: '已同步资料' }).click()
    const records = desktop.getByRole('tabpanel', { name: '已同步资料' })
    await records.getByText('模拟项目一期结算').waitFor()
    assert.equal(await records.getByText('模拟缺失合同编号').count(), 0)
    await records.getByRole('button', { name: /^HT-/ }).first().click()
    await desktop.getByRole('link', { name: '查看工作台业务记录' }).waitFor()
    await desktop.getByRole('dialog').getByRole('button', { name: /close|关闭/i }).click()
    return shot(desktop, '03-已同步与业务关联')
  })
  await step('schedule', '在核对首版后启用定时同步', async () => {
    await desktop.getByRole('tab', { name: '同步设置' }).click()
    await desktop.getByRole('tabpanel', { name: '同步设置' }).locator('.el-switch').click()
    await desktop.getByRole('button', { name: '保存设置', exact: true }).click()
    await desktop.getByText('同步设置已保存').waitFor()
    await desktop.locator('.active-title').getByText('每 2 小时').waitFor()
  })
  await step('mobile', '390px 浏览器可查看已同步资料', async () => {
    const mobile = await loginPage(browser, 'admin', { width: 390, height: 844 })
    await mobile.goto(WEB + '/wecom-sync/collections')
    await mobile.getByRole('tabpanel', { name: '已同步资料' }).getByText('模拟项目一期结算').waitFor()
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 390)
    return shot(mobile, '04-手机查看同步资料')
  })
} finally {
  await browser.close()
  const result = save()
  if (result.failed) process.exitCode = 1
}
