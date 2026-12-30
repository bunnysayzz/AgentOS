import AxeBuilder from '@axe-core/playwright'
import { expect, test } from '@playwright/test'

/**
 * Accessibility checks on key pages. Serious and critical axe
 * violations fail; minor and moderate are reported in the test
 * output so they can be fixed without blocking every PR on day one.
 */
const PAGES = ['/', '/agents', '/tools', '/workflows', '/settings']

for (const path of PAGES) {
  test(`no serious a11y violations on ${path}`, async ({ page }) => {
    await page.goto(path)
    await page.waitForLoadState('networkidle').catch(() => {})
    const results = await new AxeBuilder({ page }).analyze()
    const blocking = results.violations.filter(
      (v) => v.impact === 'serious' || v.impact === 'critical',
    )
    if (results.violations.length > blocking.length) {
      console.log(
        `a11y non-blocking on ${path}:`,
        results.violations
          .filter((v) => v.impact !== 'serious' && v.impact !== 'critical')
          .map((v) => `${v.id} (${v.impact})`)
          .join(', '),
      )
    }
    expect(
      blocking.flatMap((v) => v.nodes.map((n) => `${v.id}: ${n.html}`)),
      `serious/critical a11y violations on ${path}`,
    ).toEqual([])
  })
}
