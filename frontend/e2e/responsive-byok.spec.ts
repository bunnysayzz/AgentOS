import { expect, test, type Page } from '@playwright/test'
import fs from 'fs'

// The sandbox cache holds chromium-1255; the installed Playwright wants
// 1234, and downloading it is not available here. Point at the cached
// build only when it exists: CI runners download their own browser, so
// the spec must not hardcode this path there.
const SANDBOX_CHROMIUM =
  '/home/hatch/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome'

test.use({
  ...(fs.existsSync(SANDBOX_CHROMIUM)
    ? { launchOptions: { executablePath: SANDBOX_CHROMIUM } }
    : {}),
})

/**
 * Responsive checks for the BYOK screens (custom provider, secrets,
 * custom MCP servers): phone 360px, tablet 768px, laptop 1280px.
 *
 * Runs against the real stack (FastAPI :8000 in local mode + Vite :5173),
 * same as the other e2e specs. Every page asserts no horizontal overflow
 * (document scrollWidth <= viewport width) and screenshots the new forms
 * open, so a regression shows up as a failing assertion, not a silent
 * overlap. Local mode has no sign-in; a workspace is created via the API
 * and selected through the persisted workspace store before the
 * workspace-scoped pages load.
 */

const VIEWPORTS = [
  { name: 'phone', width: 360, height: 780 },
  { name: 'tablet', width: 768, height: 1024 },
  { name: 'laptop', width: 1280, height: 800 },
] as const

async function assertNoHorizontalOverflow(page: Page, where: string) {
  const overflow = await page.evaluate(() => {
    const doc = document.documentElement
    return { scrollWidth: doc.scrollWidth, innerWidth: window.innerWidth }
  })
  expect(
    overflow.scrollWidth,
    `${where}: page overflows horizontally (${overflow.scrollWidth} > ${overflow.innerWidth})`,
  ).toBeLessThanOrEqual(overflow.innerWidth)
}

async function createWorkspace(request: import('@playwright/test').APIRequestContext) {
  const resp = await request.post('http://127.0.0.1:8000/api/v1/workspaces/', {
    data: { name: 'Responsive Test', description: 'e2e viewport checks' },
  })
  expect(resp.ok()).toBeTruthy()
  const ws = await resp.json()
  return ws as { id: string; name: string }
}

test.describe('BYOK screens are responsive', () => {
  let wsId = ''
  let wsName = ''

  test.beforeAll(async ({ request }) => {
    const ws = await createWorkspace(request)
    wsId = ws.id
    wsName = ws.name
  })

  for (const vp of VIEWPORTS) {
    test(`providers page at ${vp.name} (${vp.width}px)`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height })
      await page.goto('/providers')
      await expect(page.getByRole('heading', { name: 'LLM Providers' })).toBeVisible()
      // One add-provider card: Custom is a pill in the same picker.
      await expect(page.getByRole('button', { name: 'Custom', exact: true })).toBeVisible()
      await page.getByRole('button', { name: 'Custom', exact: true }).click()
      await expect(page.getByLabel(/Base URL/)).toBeVisible()
      await assertNoHorizontalOverflow(page, `providers ${vp.name}`)
      await page.screenshot({ path: `test-results/responsive-providers-${vp.name}.png`, fullPage: true })
    })

    test(`MCP gateway servers tab at ${vp.name} (${vp.width}px)`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height })
      await page.addInitScript(
        ({ id, name }) => {
          localStorage.setItem(
            'agentos-workspace',
            JSON.stringify({ state: { selectedWorkspaceId: id, selectedWorkspaceName: name }, version: 0 }),
          )
        },
        { id: wsId, name: wsName },
      )
      await page.goto('/mcp')
      await page.getByRole('tab', { name: 'Servers' }).click()
      await expect(page.getByText('Your MCP servers')).toBeVisible()
      await assertNoHorizontalOverflow(page, `mcp servers ${vp.name}`)
      // Open the add-server form: the widest new UI on this page.
      await page.getByRole('button', { name: /Add MCP server/ }).click()
      await expect(page.getByLabel(/Server URL/)).toBeVisible()
      await assertNoHorizontalOverflow(page, `mcp servers form ${vp.name}`)
      await page.screenshot({ path: `test-results/responsive-mcp-${vp.name}.png`, fullPage: true })
    })

    test(`secrets page at ${vp.name} (${vp.width}px)`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height })
      await page.addInitScript(
        ({ id, name }) => {
          localStorage.setItem(
            'agentos-workspace',
            JSON.stringify({ state: { selectedWorkspaceId: id, selectedWorkspaceName: name }, version: 0 }),
          )
        },
        { id: wsId, name: wsName },
      )
      await page.goto('/secrets')
      await expect(page.getByRole('heading', { name: 'Secrets', exact: true })).toBeVisible()
      await assertNoHorizontalOverflow(page, `secrets ${vp.name}`)
      // Open the create modal: stacked fields, full-width buttons on mobile.
      await page.getByRole('button', { name: /New Secret/ }).first().click()
      await expect(page.getByPlaceholder('sk-...')).toBeVisible()
      await assertNoHorizontalOverflow(page, `secrets modal ${vp.name}`)
      await page.screenshot({ path: `test-results/responsive-secrets-${vp.name}.png`, fullPage: true })
    })
  }
})
