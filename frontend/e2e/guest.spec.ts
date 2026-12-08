import { expect, test } from '@playwright/test'

/**
 * Guest-mode smoke tests against the REAL stack (FastAPI :8000 + Vite :5173).
 * These flows need no Firebase credentials: guests can browse every page
 * (nothing is locked behind a login wall), so these double as a smoke test
 * for the app shell, routing, and public pages.
 *
 * Guest vs local mode: guest mode is browse-only on the public demo, while
 * local mode (VITE_LOCAL_MODE=1) has no guest hero and no sign-in form:
 * the user is already the local user. Tests that assert guest-only UI skip
 * in local mode; the rest (routing, gallery, 404) hold in both modes.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'

test.describe('guest flows', () => {
  test('dashboard shows the demo workspace to guests, not the landing hero', async ({ page }) => {
    test.skip(isLocalMode, 'local mode has no guest view or sign-in links')
    await page.goto('/')

    // App shell: sidebar branding + navigation sections
    const sidebar = page.locator('aside')
    await expect(sidebar.getByText('AgentOS', { exact: true })).toBeVisible()
    await expect(sidebar.getByText('Dashboard', { exact: true })).toBeVisible()
    await expect(sidebar.getByText('MCP Gateway', { exact: true })).toBeVisible()
    await expect(sidebar.getByText('Evaluations', { exact: true })).toBeVisible()

    // Guest banner (persistent, on every guest-readable page)
    await expect(page.getByText(/guest demo - read-only/i)).toBeVisible()

    // Demo workspace stats, not the landing hero
    await expect(page.getByRole('heading', { level: 1, name: /try the demo workspace/i })).toBeVisible()
    await expect(page.getByRole('link', { name: /sign up to save your work/i })).toBeVisible()
    await expect(page.getByText(/build agents that/i)).toHaveCount(0)

    // Demo stat cards
    await expect(page.getByText('Agents', { exact: true }).first()).toBeVisible()
    await expect(page.getByText('Workflows', { exact: true }).first()).toBeVisible()
  })

  test('quick actions navigate to their pages (guest mode browses freely)', async ({ page }) => {
    await page.goto('/')
    await page.getByText('New Agent', { exact: true }).click()

    await page.waitForURL(/\/agents/)
    await expect(page.getByRole('heading', { level: 1, name: 'Agents' }).first()).toBeVisible()
  })

  test('gallery is public and lists agents or a graceful empty state', async ({ page }) => {
    await page.goto('/gallery')

    await expect(page.getByRole('heading', { level: 1, name: 'Gallery' })).toBeVisible()
    // Loading skeletons carry .card too, so count-then-expect races the
    // load: the count can see skeletons that unmount when the empty
    // state lands. Wait for the page to settle first: real cards have
    // .card.group, skeletons do not.
    await expect(
      page.getByText(/no agents published yet/i).or(page.locator('.card.group').first()),
    ).toBeVisible()
    const cards = page.locator('.card.group')
    if ((await cards.count()) > 0) {
      await expect(cards.first()).toBeVisible()
    } else {
      await expect(page.getByText(/no agents|coming soon|empty/i).first()).toBeVisible()
    }
  })

  test('unknown routes render the 404 page', async ({ page }) => {
    await page.goto('/this-route-does-not-exist')

    await expect(page.getByRole('heading', { level: 1, name: 'Page not found' })).toBeVisible()
    await expect(page.getByRole('link', { name: /go to dashboard/i })).toBeVisible()
  })

  test('login page renders the sign-in form', async ({ page }) => {
    test.skip(isLocalMode, 'local mode has no sign-in form')
    await page.goto('/login')

    await expect(page.getByPlaceholder('you@example.com')).toBeVisible()
    await expect(page.getByRole('button', { name: /sign in with google/i })).toBeVisible()
  })
})
