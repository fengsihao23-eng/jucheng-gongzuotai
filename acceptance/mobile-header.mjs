// 手机顶栏保留副驾，完整工作台和同步入口在导航抽屉里。
export async function checkMobileHeader(page, title) {
  const trigger = page.getByRole('button', { name: /打开导航菜单/ })
  await trigger.waitFor()
  const fits = await page.locator('header.top').evaluate(header => {
    const bar = header.getBoundingClientRect()
    return bar.right <= innerWidth && header.scrollWidth <= header.clientWidth &&
      ['.menu-trigger', '.avatar', '.xj-copilot-btn', '.icon-btn'].every(selector => {
        const el = header.querySelector(selector)
        if (!el) return false
        const rect = el.getBoundingClientRect()
        return rect.width >= 31 && rect.height >= 31 && rect.left >= 0 && rect.right <= innerWidth &&
          rect.top >= bar.top && rect.bottom <= bar.bottom &&
          el.scrollHeight <= 44 && el.scrollWidth <= el.clientWidth + 1
      })
  })
  if (!fits || (await trigger.innerText()).trim() !== title) return false
  await trigger.click()
  const menu = page.getByRole('dialog', { name: '导航菜单' })
  await menu.waitFor()
  const tools = await menu.getByRole('button', { name: '全屏小聚' }).isVisible() &&
    await menu.getByRole('link', { name: '模块同步管理' }).isVisible()
  await menu.getByRole('button', { name: '关闭导航菜单' }).click()
  await menu.waitFor({ state: 'hidden' })
  return tools
}
