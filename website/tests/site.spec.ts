import { test, expect } from '@playwright/test'
import { AxeBuilder } from '@axe-core/playwright'

test('tour, full screenshot, linked guide and installer', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.goto('/', { waitUntil: 'networkidle' })
  await page.getByRole('button', { name: 'Copy install command' }).click()
  const command = 'curl -fsSL https://github.com/digglepress/bumble-cd/releases/latest/download/install.sh | sudo bash'
  await expect(page.locator('.command code')).toHaveText(command)
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(command)
  await page.getByRole('button', { name: 'Backups', exact: true }).click()
  await page.getByRole('button', { name: /Expand Backups/ }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect
    .poll(() => dialog.locator('img').evaluate((img) => (img as HTMLImageElement).naturalWidth))
    .toBeGreaterThan(1900)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await page.getByRole('link', { name: 'Read guide' }).click()
  await expect(page).toHaveURL(/\/docs\/preview\/backups\/$/)
  await page.getByRole('link', { name: /Read stable docs/ }).click()
  await expect(page).toHaveURL(/\/docs\/backups\/$/)
  await page.getByRole('link', { name: 'Documentation', exact: true }).first().click()
  await expect(page).toHaveURL(/\/docs\/$/)
})

test('search keeps channels separate, handles no results and keyboard navigation', async ({ page }) => {
  await page.goto('/docs/', { waitUntil: 'networkidle' })
  await page.keyboard.press('Control+k')
  const dialog = page.getByRole('dialog')
  const search = dialog.getByRole('textbox')
  await expect(search).toBeFocused()
  await search.fill('zzzzznotfoundxyz')
  await expect(dialog).toContainText('No results')
  await search.fill('backup')
  await expect(dialog.getByRole('link').first()).toHaveAttribute('href', '/docs/backups/')
  await dialog.getByLabel('Search version').selectOption('Preview')
  await expect(dialog.getByRole('link').first()).toHaveAttribute('href', '/docs/preview/backups/')
  await search.press('Enter')
  await expect(page).toHaveURL(/\/docs\/preview\/backups\/$/)
})

for (const width of [390, 1440]) {
  test('navigation, dark mode and page width at ' + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 870 })
    await page.emulateMedia({ colorScheme: 'dark' })
    for (const path of ['/', '/docs/', '/docs/preview/health/', '/docs/api/']) {
      await page.goto(path, { waitUntil: 'networkidle' })
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      if (path === '/docs/') {
        await expect(page.locator('article .shot-link img')).toHaveAttribute(
          'src',
          /dashboard-dark.png$/,
        )
      }
    }
    if (width < 600) {
      await page.getByRole('button', { name: /toggle navigation/i }).click()
      await expect(page.locator('.navbar-sidebar')).toBeVisible()
    }
  })
}

for (const path of ['/', '/docs/install/', '/docs/preview/monitoring/']) {
  test('accessibility ' + path, async ({ page }) => {
    await page.goto(path, { waitUntil: 'networkidle' })
    const { violations } = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
      .analyze()
    expect(violations.map(({ id, nodes }) => [id, nodes.map((n) => n.target)])).toEqual([])
  })
}
