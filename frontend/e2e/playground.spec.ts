import { expect, test } from '@playwright/test'

/**
 * Playground smoke tests against the REAL stack (FastAPI :8000 + Vite :5173).
 *
 * The Playground is the one place to test an agent, an orchestrator, or
 * a super-agent team live: chat on the left, a run inspector on the right
 * that shows every tool call, token, and cost as the run streams, then the
 * stored trace from the same run store Dashboard and Telemetry read.
 *
 * A full live run needs a provider key, so the streamed-run path is
 * covered by the vitest suite (Playground.test.tsx), which drives the
 * real SSE frames through ChatInterface into the inspector. These specs
 * lock the routing, the guest empty state, and the layout instead.
 *
 * Guest vs local mode: guests see the sign-in empty state; in local
 * mode (VITE_LOCAL_MODE=1) the user is already the local user, so the
 * selector (or the no-agents empty state) shows instead.
 */

const isLocalMode = process.env.VITE_LOCAL_MODE === '1'

test.describe('playground', () => {
  test('sidebar links to the Playground under Test & Ship', async ({ page }) => {
    await page.goto('/dashboard')
    const sidebar = page.locator('aside')
    await expect(sidebar.getByText('Test & Ship', { exact: true })).toBeVisible()
    await sidebar.getByRole('link', { name: 'Playground' }).click()
    await page.waitForURL(/\/playground/)
    await expect(page.getByRole('heading', { level: 1, name: 'Playground' })).toBeVisible()
  })

  test('guest sees the sign-in empty state, not a chat box', async ({ page }) => {
    test.skip(isLocalMode, 'local mode has no guest view')
    await page.goto('/playground')

    await expect(page.getByRole('heading', { level: 1, name: 'Playground' })).toBeVisible()
    await expect(page.getByText('Sign in to test your agents')).toBeVisible()
    await expect(page.getByRole('link', { name: /browse the gallery/i })).toBeVisible()
    await expect(page.getByPlaceholder('Type a message...')).toHaveCount(0)
  })

  test('signed-in user gets the kind toggle and a target selector', async ({ page }) => {
    test.skip(!isLocalMode, 'shared mode has no signed-in local user in CI')
    await page.goto('/playground')

    await expect(page.getByRole('heading', { level: 1, name: 'Playground' })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Agent', exact: true })).toBeVisible()
    await expect(page.getByRole('tab', { name: 'Orchestrator', exact: true })).toBeVisible()
    await expect(page.getByRole('tab', { name: /Super-agent/ })).toBeVisible()
    // Either a target is selected (chat + inspector) or the workspace
    // has none yet (create-agent empty state). Both are valid; the
    // page must never render a blank main area.
    const chat = page.getByPlaceholder('Type a message...')
    const empty = page.getByText(/No agents yet|No teams yet/)
    await expect(chat.or(empty).first()).toBeVisible()
  })

  test('playground has no horizontal overflow at mobile width', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 })
    await page.goto('/playground')
    await expect(page.getByRole('heading', { level: 1, name: 'Playground' })).toBeVisible()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
    expect(overflow, 'page scrolls sideways').toBeLessThanOrEqual(0)
  })
})
