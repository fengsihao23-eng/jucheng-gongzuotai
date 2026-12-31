import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { API, WEB, OUT, call, loginPage } from './lib.mjs'
import { MENU_GROUPS } from '../frontend/src/config/menu.js'

for (const url of [WEB, API]) assert.ok(['localhost', '127.0.0.1'].includes(new URL(url).hostname))
assert.equal((await fetch(API + '/health').then(r => r.json())).env, 'test')
const who = (await call('admin', 'GET', '/admin/users', { keyword: 'chenjing' })).items[0]
const url = '/admin/users/' + who.id
const read = () => call('admin', 'GET', url + '/effective-permissions')
const original = await read()
const roles = await call('admin', 'GET', '/admin/roles')
const browser = await chromium.launch({ executablePath: process.env.CHROME_BIN || undefined })
const admin = await loginPage(browser, 'admin', { width: 1480, height: 1030 })
const worker = await loginPage(browser, 'chenjing')
const errors = []
for (const page of [admin, worker]) {
  page.setDefaultTimeout(7000)
  page.on('pageerror', e => errors.push(e.message))
}
const card = admin.getByRole('dialog', { name: '个人有效权限', exact: true })
const controls = card.locator('.permission-groups')
const box = (name, panel = controls) => panel.getByRole('checkbox', { name, exact: true })
const toggle = async (name, panel = controls) => box(name, panel).locator('xpath=ancestor::label[1]').click()
const save = async () => {
  const reply = admin.waitForResponse(r => r.url().endsWith(url + '/permissions') && r.request().method() === 'PUT')
  await card.getByRole('button', { name: '保存此人权限' }).click()
  const response = await reply
  assert.equal(response.status(), 200, (await response.text()).slice(0, 80))
  await card.getByRole('status').getByText('已保存 ' + who.name + ' 的权限').waitFor()
}
try {
  await admin.goto(WEB + '/admin')
  await admin.getByRole('button', { name: /^财务部，/ }).click()
  await admin.getByRole('button', { name: '查看 ' + who.name + ' 的权限' }).click()
  await card.getByText('单独配置', { exact: true }).click()
  await controls.waitFor()
  const allLabels = await controls.locator('.el-checkbox__label').allTextContents()
  const labels = allLabels.map(x => x.trim())
  for (const entry of MENU_GROUPS.flatMap(g => g.items.flatMap(item => [item, ...(item.children || [])]))) {
    assert(labels.includes(entry.label), '导航缺少权限 ' + entry.label)
  }
  for (const group of roles.permission_groups) {
    for (const label of [...Object.values(group.sections), ...Object.values(group.buttons)]) {
      assert(labels.includes(label), '目录缺少功能 ' + label)
    }
  }
  for (const name of ['共享会议库', '小聚治理与早报', '企业微信同步', '小聚整理', '售后处理登记', '车辆管理', '财务核对',
    '一键报警无人值守', '项目回款报告', '回款执行情况', '经营大屏', '零星回款', '消息通知', '个人中心', '企业微信接口']) {
    assert.equal(labels.filter(x => x === name).length, 1, name)
  }
  const search = controls.getByRole('textbox', { name: '搜索权限' })
  await search.fill('校付通')
  await toggle('校付通咨询总汇')
  assert(await box('客服部').isChecked())
  assert(!await box('客服工单').isChecked())
  assert(!await box('日常咨询总汇').isChecked())
  await admin.screenshot({ path: OUT + '/screens/permissions-cs.png' })
  await search.fill('财务核对')
  await toggle('财务核对')
  await admin.screenshot({ path: OUT + '/screens/permissions-finance.png' })
  await search.fill('财务数据')
  await toggle('财务数据')
  await search.fill('财务核对')
  assert(await box('登记项目成本').isChecked())
  assert(await box('上传税务资料').isChecked())
  await search.fill('共享会议库')
  await toggle('共享会议库')
  await admin.screenshot({ path: OUT + '/screens/permissions-public.png' })
  await search.fill('')
  await save()
  const state = await read()
  assert.deepEqual(state.sections.service, ['xft'])
  assert(!state.sections.profit.includes('review'))
  assert(!state.sections.workspace.includes('meetings'))
  await worker.goto(WEB + '/service/xft')
  const nav = worker.getByRole('navigation', { name: '主导航' })
  await nav.getByText('校付通咨询总汇').waitFor()
  for (const link of ['客服绩效', '日常咨询总汇', '客服工单', '共享会议库']) {
    assert.equal(await nav.getByText(link, { exact: true }).count(), 0)
  }
  for (const path of ['/service/consult', '/meetings']) {
    await worker.goto(WEB + path)
    await worker.waitForURL('**/403')
  }
  await worker.goto(WEB + '/profit')
  await worker.getByRole('button', { name: '生成经营报表' }).waitFor()
  assert.equal(await worker.getByRole('button', { name: '财务核对', exact: true }).count(), 0)
  await worker.goto(WEB + '/service/xft')
  await nav.getByText('校付通咨询总汇').waitFor()
  await toggle('校付通咨询总汇')
  await save()
  await worker.evaluate(() => window.dispatchEvent(new Event('focus')))
  await worker.waitForURL('**/403')
  await admin.goto(WEB + '/admin')
  await admin.getByRole('button', { name: /^财务部，/ }).click()
  await admin.getByRole('tab', { name: '角色规则' }).click()
  await admin.locator('.role-rule').filter({ hasText: 'CW-01' }).getByRole('button', { name: '调整角色规则' }).click()
  const role = admin.getByRole('dialog', { name: /调整共享角色规则/ })
  await box('财务核对', role).locator('xpath=ancestor::label[1]').waitFor()
  assert(await box('共享会议库', role).isChecked())
  await toggle('共享会议库', role)
  assert(!await box('共享会议库', role).isChecked())
  await role.getByRole('button', { name: '取消', exact: true }).click()
  assert.deepEqual(errors, [])
  console.log('PASS all menu labels and enabled actions, independent grants, revocation, account-level navigation')
} catch (e) {
  await admin.screenshot({ path: OUT + '/screens/failed.png' })
  console.log(errors)
  throw e
} finally {
  const latest = await read()
  await call('admin', 'PUT', url + '/permissions', { role_codes: original.assigned_roles, permissions: original.individual_permissions,
    all_project_access: original.all_project_access, all_business_access: original.all_business_access,
    workbench_enabled: original.workbench_enabled, expected_revision: latest.permission_revision })
  await browser.close()
}
