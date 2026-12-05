import { expect, test } from '@playwright/test'

/**
 * Responsive checks for the Admin Settings page (and the dashboard shell
 * around it), tagged @mobile so they run on the device projects in
 * playwright.config.ts (iPhone 15, Pixel 7, iPad Pro 11) instead of the
 * desktop project. Resizing a desktop window is not mobile coverage: the
 * device projects give real mobile emulation (touch, mobile UA, DPR).
 *
 * Local mode only: Admin Settings needs a superuser, and in CI e2e the
 * local user is one. In shared mode this spec skips.
 */
const isLocalMode = process.env.VITE_LOCAL_MODE === '1'

const WIDTHS = [360, 768, 1024, 1440]

async function assertNoHorizontalOverflow(page: import('@playwright/test').Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow, 'page scrolls sideways').toBeLessThanOrEqual(0)
}

test.describe('responsive admin settings @mobile', () => {
  test.beforeEach(() => {
    test.skip(!isLocalMode, 'local mode only: Admin Settings needs the local superuser')
  })

  test('settings page has no horizontal overflow at 360/768/1024/1440', async ({ page }) => {
    await page.goto('/settings?tab=admin')
    await expect(page.getByRole('heading', { level: 2, name: 'Admin Settings' })).toBeVisible()
    for (const width of WIDTHS) {
      await page.setViewportSize({ width, height: 800 })
      await page.waitForTimeout(100)
      await assertNoHorizontalOverflow(page)
      // Header actions and the search box stay visible and usable.
      await expect(page.getByLabel('Search settings')).toBeVisible()
      await expect(page.getByRole('button', { name: 'Save settings' }).first()).toBeVisible()
    }
  })

  test('settings search and section filter work by tap', async ({ page }) => {
    await page.goto('/settings?tab=admin')
    await expect(page.getByRole('heading', { level: 2, name: 'Admin Settings' })).toBeVisible()
    const search = page.getByLabel('Search settings')
    await search.tap()
    await search.fill('password')
    await expect(page.getByText('Minimum password length')).toBeVisible()
    await expect(page.getByRole('switch', { name: 'Demo mode' })).toHaveCount(0)
    await expect(page.getByText('Showing 1 of 26 settings for "password".')).toBeVisible()
    await assertNoHorizontalOverflow(page)

    await page.getByLabel('Search settings').fill('')
    await page.getByRole('button', { name: 'Retention' }).tap()
    await expect(page.getByText('Telemetry retention (days)')).toBeVisible()
    await expect(page.getByText('Minimum password length')).toHaveCount(0)
    await assertNoHorizontalOverflow(page)
  })

  test('SSO section and profile 2FA section have no overflow at phone width', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/settings?tab=admin')
    await expect(page.getByRole('heading', { level: 2, name: 'Admin Settings' })).toBeVisible()
    await page.getByLabel('Search settings').fill('sso')
    await expect(page.getByText('Single sign-on (OIDC)')).toBeVisible()
    await expect(page.getByText('SSO issuer URL')).toBeVisible()
    await assertNoHorizontalOverflow(page)

    await page.goto('/settings?tab=security')
    await expect(page.getByText('Two-factor authentication')).toBeVisible()
    await assertNoHorizontalOverflow(page)
  })

  test('dashboard has no horizontal overflow at phone width', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/dashboard')
    await page.waitForTimeout(300)
    await assertNoHorizontalOverflow(page)
  })
})
