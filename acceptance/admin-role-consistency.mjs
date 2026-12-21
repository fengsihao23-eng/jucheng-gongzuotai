import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { API, WEB, OUT, call, loginPage, save, step } from './lib.mjs'

for (const address of [API, WEB]) {
  assert.ok(['localhost', '127.0.0.1'].includes(new URL(address).hostname))
  const health = await fetch(address + '/health').then(r => r.json())
  assert.equal(health.env, 'test')
  assert.equal(health.mode, 'mock')
  assert.equal(health.overrides, '')
}
const browser = await chromium.launch(process.env.CHROME_BIN ? { executablePath: process.env.CHROME_BIN } : { channel: 'chrome' })
const admin = await loginPage(browser, 'admin')
admin.setDefaultTimeout(6000)
const account = await call('chenjing', 'GET', '/auth/me')
const path = `/admin/users/${account.id}`
const read = () => call('admin', 'GET', path + '/effective-permissions')
const before = await read()
const card = admin.getByRole('dialog', { name: '个人有效权限', exact: true })
const box = name => card.getByRole('checkbox', { name, exact: true })
const clickBox = name => box(name).locator('xpath=ancestor::label').click()
const mode = label => card.getByText(label, { exact: true }).first().click()
const accountState = () => call('chenjing', 'GET', '/auth/me')
const status = async endpoint => (await call('chenjing', 'GET', endpoint, undefined, { raw: true })).status
const assistantState = () => card.locator('.assistant-state').innerText()
const starterRole = async () => (await call('admin', 'GET', '/admin/roles')).roles.find(r => r.code === 'WB-STARTER')

async function saveCard() {
  const saved = admin.waitForResponse(response => response.url().endsWith(path + '/permissions') &&
    response.request().method() === 'PUT')
  await card.getByRole('button', { name: '保存此人权限' }).click()
  assert.equal((await saved).status(), 200)
  await card.getByRole('status').filter({ hasText: '已保存' }).waitFor()
}

async function openCard() {
  await admin.goto(WEB + '/admin')
  await admin.getByRole('button', { name: /^财务部，/ }).click()
  await admin.getByRole('button', { name: `查看 ${account.name} 的权限` }).click()
  await card.getByRole('heading', { name: account.name, exact: true }).waitFor()
}

try {
  await call('admin', 'PUT', path + '/permissions', { role_codes: ['WB-STARTER'], permissions: null,
    workbench_enabled: true, all_project_access: false, expected_revision: before.permission_revision })
  await step('ROLE-01', '基础账号的小聚入口与工作台菜单联动，切换配置方式保留草稿', async () => {
    await openCard()
    await mode('单独配置')
    assert.equal(await box('小聚').count(), 1)
    assert.equal(await box('小聚').isDisabled(), false)
    assert.equal(await box('小聚').isChecked(), false)
    assert.equal((await read()).xiaoju_enabled, false)
    await clickBox('工作台')
    assert.equal(await assistantState(), '随工作台开通')
    await mode('沿用角色')
    await mode('单独配置')
    assert.equal(await box('工作台').isChecked(), true)
    assert.equal(await assistantState(), '随工作台开通')
    assert.equal((await read()).xiaoju_enabled, false)
    await saveCard()
    assert.equal((await read()).xiaoju_enabled, true)
    assert.ok((await accountState()).menus.includes('portal'))
    assert.ok(!(await accountState()).menus.includes('xiaoju'))
    const details = card.locator('.effective-saved')
    await details.getByText('随工作台开通', { exact: true }).waitFor()
    await details.scrollIntoViewIfNeeded()
    await card.locator('.el-dialog').screenshot({ path: OUT + '/screens/admin-grants.png', animations: 'disabled' })
  })
  await step('ROLE-02', '手机宽度可查看授权明细和反馈限制，工作台与小聚无横向溢出', async () => {
    await admin.setViewportSize({ width: 390, height: 844 })
    await openCard()
    const details = card.locator('.effective-saved')
    await details.getByText(/未开通运营项目/).waitFor()
    await details.scrollIntoViewIfNeeded()
    const body = card.locator('.el-dialog__body')
    assert.ok(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1))
    await card.locator('.el-dialog').screenshot({ path: OUT + '/screens/admin-grants-mobile.png', animations: 'disabled' })
    await clickBox('工作台')
    assert.equal(await box('小聚').isChecked(), false)
    assert.equal(await assistantState(), '未开通')
    assert.equal((await read()).xiaoju_enabled, true)
  })
  await step('ROLE-03', '运营基础账号可独立开通小聚，首页和其他业务权限不变', async () => {
    await call('admin', 'PUT', path + '/permissions', { role_codes: ['WB-STARTER'],
      permissions: { menus: ['operations'], buttons: ['operations:feedback'], data_scope: 'self' },
      expected_revision: (await read()).permission_revision })
    await openCard()
    const initial = await accountState()
    assert.equal(initial.xiaoju_enabled, false)
    assert.equal(await status('/assistant/sessions'), 403)
    await clickBox('小聚')
    assert.equal(await assistantState(), '单独开通')
    assert.equal(await box('工作台').isChecked(), false)
    assert.equal(await status('/assistant/sessions'), 403)
    await saveCard()
    const enabled = await accountState()
    assert.equal(enabled.xiaoju_enabled, true)
    assert.deepEqual(enabled.menus, ['operations', 'xiaoju'])
    for (const key of ['buttons', 'data_scope', 'all_project_access', 'all_business_access', 'sections']) {
      assert.deepEqual(enabled[key], initial[key])
    }
    assert.equal(await status('/portal/cards'), 403)
    assert.equal(await status('/assistant/sessions'), 200)
    const employee = await loginPage(browser, 'chenjing')
    await employee.goto(WEB + '/xiaoju')
    await employee.locator('.xj').waitFor({ timeout: 6000 })
    await employee.close()
    await box('小聚').locator('xpath=ancestor::label').scrollIntoViewIfNeeded()
    await card.locator('.el-dialog').screenshot({ path: OUT + '/screens/admin-independent-xiaoju.png', animations: 'disabled' })
  })
  await step('ROLE-04', '撤回小聚后原登录会话立即停止访问，运营权限保留', async () => {
    await openCard()
    assert.equal(await box('小聚').isChecked(), true)
    await clickBox('小聚')
    await saveCard()
    assert.equal((await read()).xiaoju_enabled, false)
    assert.deepEqual((await accountState()).menus, ['operations'])
    assert.equal(await status('/assistant/sessions'), 403)
    assert.equal(await status('/operations'), 200)
  })
  await step('ROLE-05', '共享基础角色可单独授权小聚并撤回，不覆盖个人设置', async () => {
    await admin.setViewportSize({ width: 1440, height: 900 })
    const starter = await starterRole()
    assert.ok(!starter.menus.includes('xiaoju') && !starter.menus.includes('portal'))
    async function toggleRule() {
      await admin.goto(WEB + '/admin')
      await admin.getByRole('button', { name: /^财务部，/ }).click()
      await admin.getByRole('tab', { name: '角色规则' }).click()
      const rule = admin.locator('.role-rule').filter({ hasText: 'WB-STARTER' })
      await rule.getByRole('button', { name: '调整角色规则' }).click()
      const editor = admin.getByRole('dialog', { name: /调整共享角色规则/ })
      await editor.getByRole('checkbox', { name: '小聚', exact: true }).locator('xpath=ancestor::label').click()
      const saved = admin.waitForResponse(response => response.url().endsWith('/admin/roles/WB-STARTER') &&
        response.request().method() === 'PUT')
      await editor.getByRole('button', { name: '保存', exact: true }).click()
      assert.equal((await saved).status(), 200)
    }
    try {
      await toggleRule()
      assert.equal((await accountState()).xiaoju_enabled, false)
      await call('admin', 'PUT', path + '/permissions', { role_codes: ['WB-STARTER'], permissions: null,
        expected_revision: (await read()).permission_revision })
      assert.equal((await accountState()).xiaoju_enabled, true)
      assert.equal(await status('/portal/cards'), 403)
      await toggleRule()
      assert.equal((await accountState()).xiaoju_enabled, false)
    } finally {
      const current = await starterRole()
      if (current.menus.includes('xiaoju')) await call('admin', 'PUT', '/admin/roles/WB-STARTER', {
        menus: starter.menus, buttons: starter.buttons, data_scope: starter.data_scope, expected_revision: current.revision,
      })
    }
  })
} finally {
  const current = await read()
  await call('admin', 'PUT', path + '/permissions', { role_codes: before.assigned_roles,
    permissions: before.individual_permissions, expected_revision: current.permission_revision,
    all_project_access: before.all_project_access, workbench_enabled: before.workbench_enabled })
  await browser.close()
  if (save().failed) process.exitCode = 1
}
