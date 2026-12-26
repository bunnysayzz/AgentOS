import { expect, test } from '@playwright/test'

/**
 * Responsive layout regression lock for the sidebar-overlap bug
 * (Dec 5: the Prompts page rendered under the sidebar mid-navigation,
 * "New Prompt" half cut, main area black until reload).
 *
 * Root causes fixed alongside this spec:
 * - AnimatePresence mode="popLayout" popped the leaving page out of flow
 *   with a frozen position snapshot, so any layout change during the exit
 *   left the whole page under the sidebar. Route transitions are now an
 *   enter-only fade; no frame can sit under the sidebar.
 * - The sidebar width and the main margin were two hardcoded literals
 *   (w-60/md:w-16 vs md:ml-60/md:ml-16). Both now read one CSS variable,
 *   --sidebar-width, set on the layout root.
 * - The PageHeader actions row was flex-shrink-0, so at 360px the
 *   workspace picker + action button pushed the page 2-38px sideways.
 *   The row now shrinks and wraps instead.
 *
 * Tagged @mobile so it runs on the device projects in
 * playwright.config.ts (real mobile emulation, not a resized desktop
 * window); the widths are set explicitly per case, like
 * responsive.spec.ts does.
 *
 * Local mode only: the pages need the local superuser, and in CI e2e
 * the local user is one. In shared mode this spec skips.
 */
const isLocalMode = process.env.VITE_LOCAL_MODE === '1'

const WIDTHS = [360, 768, 1024, 1440]

const PAGES = [
  '/dashboard', '/agents', '/workflows', '/prompts', '/tools',
  '/artifacts', '/telemetry', '/settings', '/budget', '/webhook-debugger',
]

async function assertNoHorizontalOverflow(page: import('@playwright/test').Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow, 'page scrolls sideways').toBeLessThanOrEqual(0)
}

async function sidebarOverlap(page: import('@playwright/test').Page) {
  return page.evaluate(() => {
    // Below the md breakpoint the sidebar is an overlay drawer that is
    // meant to cover content while open; the docked-sidebar rule only
    // applies at 768px and up, where main gets its left margin.
    if (window.innerWidth < 768) return null
    const aside = document.querySelector('aside')
    if (!aside) return null
    const sb = aside.getBoundingClientRect()
    if (sb.width === 0 || sb.right <= 1) return null
    const main = document.querySelector('main')
    if (!main) return 'no main element'
    for (const el of main.querySelectorAll('*')) {
      const r = el.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue
      if (r.left < sb.right - 1 && r.right > 2 && r.top < window.innerHeight && r.bottom > 0) {
        const cs = getComputedStyle(el)
        if (cs.position === 'fixed' || cs.position === 'absolute') continue
        const text = (el.textContent || '').trim().slice(0, 40)
        return `${el.tagName.toLowerCase()} "${text}" x=${Math.round(r.left)}..${Math.round(r.right)} sidebarRight=${Math.round(sb.right)} route=${location.pathname}`
      }
    }
    return null
  })
}

async function assertNoSidebarOverlap(
  page: import('@playwright/test').Page,
  settle = true,
) {
  if (!settle) {
    // Mid-transition frame check: immediate, no polling.
    expect(await sidebarOverlap(page), 'content overlaps the sidebar').toBeNull()
    return
  }
  // Poll until the layout settles (#462): enter animations and the
  // 300ms sidebar transition can put a frame under the sidebar
  // mid-navigation at 768px while the settled layout is clean. A
  // persistent overlap still fails, with the element named.
  await expect
    .poll(() => sidebarOverlap(page), {
      message: 'content overlaps the sidebar',
      timeout: 5_000,
    })
    .toBeNull()
}

test.describe('responsive layout @mobile', () => {
  // A workspace of our own, created via the API and selected through the
  // persisted workspace store before pages load (same pattern as
  // responsive-byok.spec.ts). Relying on Layout's auto-select of the
  // first workspace races: a fresh context with no selection can sit on
  // the "Select a workspace" gate while the list query resolves, and
  // under a loaded shared backend that gate can win the 10s expect.
  let wsId = ''
  let wsName = ''

  test.beforeAll(async ({ request }) => {
    test.skip(!isLocalMode, 'local mode only: pages need the local superuser')
    // Prefer the local mode default workspace ("Local Workspace", created
    // on first use): a GET never writes, so it cannot collide with
    // another spec's workspace-creating beforeAll on the shared SQLite
    // backend. A concurrent POST there 500s with a locked DB, which is
    // what killed this spec's first CI run with the fix. Only create a
    // workspace if the list comes back empty, with retries.
    const list = await request.get('http://127.0.0.1:8000/api/v1/workspaces/')
    if (list.ok()) {
      const workspaces = await list.json()
      if (Array.isArray(workspaces) && workspaces.length > 0) {
        wsId = workspaces[0].id
        wsName = workspaces[0].name
        return
      }
    }
    for (let attempt = 0; attempt < 3; attempt++) {
      const resp = await request.post('http://127.0.0.1:8000/api/v1/workspaces/', {
        data: { name: 'Responsive Layout', description: 'e2e layout checks' },
      })
      if (resp.ok()) {
        const ws = await resp.json()
        wsId = ws.id
        wsName = ws.name
        return
      }
      await new Promise((r) => setTimeout(r, 500))
    }
    throw new Error('could not get or create a workspace for the layout spec')
  })

  test.beforeEach(() => {
    test.skip(!isLocalMode, 'local mode only: pages need the local superuser')
  })

  async function seedWorkspace(page: import('@playwright/test').Page) {
    // Context-level init script: one call per test, applies to every page
    // the context creates (the sweep opens a fresh page per route).
    // Per-page addInitScript timed out under a loaded shared backend,
    // and a fresh context with no selection can sit on the "Select a
    // workspace" gate while the list query resolves.
    await page.context().addInitScript(
      ({ id, name }: { id: string; name: string }) => {
        localStorage.setItem(
          'agentos-workspace',
          JSON.stringify({ state: { selectedWorkspaceId: id, selectedWorkspaceName: name }, version: 0 }),
        )
      },
      { id: wsId, name: wsName },
    )
  }

  // One test per width: navigate through the sidebar like a real user.
  // Full page loads per route are out: reusing one page across many
  // navigations in an emulated mobile context exhausts the renderer
  // after ~6 loads on small VMs, and ten cold loads per test blows the
  // test timeout when the dev server is under load. SPA navigation
  // renders the same page components and is what a user actually does.
  for (const width of WIDTHS) {
    test(`no page scrolls sideways or overlaps the sidebar at ${width}px`, async ({ page }) => {
      test.setTimeout(120_000)
      await seedWorkspace(page)
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/dashboard', { waitUntil: 'domcontentloaded' })
      // Cold load: the bundle + workspace query can be slow when the dev
      // server is under load, so the first heading gets 30s.
      await expect(page.locator('main h1').first()).toBeVisible({ timeout: 30_000 })
      for (const route of PAGES) {
        if (route !== '/dashboard') {
          if (route === '/webhook-debugger') {
            // No sidebar entry in this state (/webhook-debugger hides
            // under More until the workspace has its first agent): the
            // route still works by direct URL, so navigate that way. The
            // layout assertions below are about the rendered page, not
            // how it was reached.
            await page.goto(route, { waitUntil: 'domcontentloaded' })
          } else if (width < 768) {
            // Below md the sidebar is a drawer that closes on navigate.
            await page.getByRole('button', { name: 'Open sidebar' }).click()
            await page.waitForTimeout(300)
            if (route === '/settings') {
              await page.locator('aside button', { hasText: 'Settings' }).click()
            } else {
              await page.locator(`aside a[href="${route}"]`).first().click()
            }
          } else if (route === '/settings') {
            await page.locator('aside button', { hasText: 'Settings' }).click()
          } else {
            await page.locator(`aside a[href="${route}"]`).first().click()
          }
          await expect(page).toHaveURL(new RegExp(route.replace('/', '\\/') + '(\\?|$)'))
          await expect(page.locator('main h1').first()).toBeVisible({ timeout: 15_000 })
          await page.waitForTimeout(300)
        }
        await assertNoHorizontalOverflow(page)
        await assertNoSidebarOverlap(page)
      }
    })
  }

  for (const width of WIDTHS) {
    test(`navigating to /prompts never puts content under the sidebar at ${width}px`, async ({ page }) => {
      await seedWorkspace(page)
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/dashboard', { waitUntil: 'domcontentloaded' })
      await page.waitForTimeout(800)
      if (width < 768) {
        await page.getByRole('button', { name: 'Open sidebar' }).click()
        await page.waitForTimeout(400)
      }
      await page.locator('aside a[href="/prompts"]').first().click()
      // Mid-transition frame: the entering page must already be in its
      // final column, never shifted under the sidebar.
      await page.waitForTimeout(80)
      await assertNoSidebarOverlap(page, false)
      await page.waitForTimeout(500)
      await expect(page.getByRole('heading', { level: 1, name: 'Prompt Registry' })).toBeVisible()
      await assertNoHorizontalOverflow(page)
      await assertNoSidebarOverlap(page)
    })
  }

  test('opening and closing the New Prompt modal leaves the page intact', async ({ page }) => {
    await seedWorkspace(page)
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/prompts', { waitUntil: 'domcontentloaded' })
    // Cold load: the app bundle + workspace query can take a while when
    // the dev server is under load, so the first heading gets 30s.
    await expect(page.getByRole('heading', { level: 1, name: 'Prompt Registry' })).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: 'New Prompt' }).first().click()
    await expect(page.getByRole('dialog', { name: 'Create Prompt' })).toBeVisible()
    await page.keyboard.press('Escape')
    await page.waitForTimeout(400)
    const heading = page.getByRole('heading', { level: 1, name: 'Prompt Registry' })
    await expect(heading).toBeVisible()
    const opacity = await heading.evaluate((el) => getComputedStyle(el).opacity)
    expect(Number(opacity), 'page stuck at opacity 0 after modal close').toBeGreaterThan(0.9)
    await assertNoHorizontalOverflow(page)
    await assertNoSidebarOverlap(page)
  })

  test('collapsing the sidebar keeps the content column aligned', async ({ page }) => {
    await seedWorkspace(page)
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto('/prompts', { waitUntil: 'domcontentloaded' })
    await expect(page.getByRole('heading', { level: 1, name: 'Prompt Registry' })).toBeVisible({ timeout: 30_000 })
    const before = await page.evaluate(() => {
      const h1 = document.querySelector('main h1')!
      const main = document.querySelector('main')!
      return { h1x: h1.getBoundingClientRect().x, ml: getComputedStyle(main).marginLeft }
    })
    await page.getByRole('button', { name: 'Collapse sidebar' }).click()
    await page.waitForTimeout(500)
    const after = await page.evaluate(() => {
      const h1 = document.querySelector('main h1')!
      const main = document.querySelector('main')!
      return { h1x: h1.getBoundingClientRect().x, ml: getComputedStyle(main).marginLeft }
    })
    // Collapsed sidebar is 64px: margin and heading move together.
    // Numeric compare with a 1px tolerance: sub-pixel rendering can
    // report 64.05px on some emulated viewports.
    expect(Math.abs(parseFloat(after.ml) - 64)).toBeLessThan(1)
    expect(after.h1x).toBeLessThan(before.h1x)
    await assertNoHorizontalOverflow(page)
    await assertNoSidebarOverlap(page)
    // And back.
    await page.getByRole('button', { name: 'Expand sidebar' }).click()
    await page.waitForTimeout(500)
    const expanded = await page.evaluate(() => getComputedStyle(document.querySelector('main')!).marginLeft)
    expect(Math.abs(parseFloat(expanded) - 240)).toBeLessThan(1)
  })
})
