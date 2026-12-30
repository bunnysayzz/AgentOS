import { defineConfig, devices } from '@playwright/test'

/**
 * E2E smoke tests - boot the real backend (FastAPI, SQLite in local mode)
 * and the real frontend (Vite dev server with /api proxy), then exercise
 * the auth flow in a headed browser.
 *
 * CI runs the backend in local mode (AGENTOS_MODE=local, see ci.yml):
 * there is no Firebase project on runners, and shared mode 500s every
 * DB-backed endpoint. Guest/auth-only specs skip in local mode by design.
 */
export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 2 : undefined,
  reporter: [['list'], ['html', { outputFolder: 'playwright-report', open: 'never' }]],
  timeout: 30_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL: 'http://127.0.0.1:5173',
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
      // @mobile-tagged specs run on the device projects below, not here.
      grepInvert: /@mobile/,
    },
    // Device projects (shadcn sidebar pattern): real mobile emulation,
    // not a resized desktop window. Each runs only @mobile-tagged specs.
    // browserName chromium: CI installs chromium only, and the iPhone
    // device defaults to webkit; viewport/touch/UA still come from the
    // device descriptor.
    // Nightly only (e2e-nightly.yml): engine coverage without
    // slowing every PR. Per-PR CI runs the chromium project only.
    {
      name: 'firefox',
      use: { ...devices['Desktop Firefox'] },
      grepInvert: /@mobile/,
    },
    {
      name: 'webkit',
      use: { ...devices['Desktop Safari'] },
      grepInvert: /@mobile/,
    },
    {
      name: 'mobile-iphone-15',
      use: { ...devices['iPhone 15'], browserName: 'chromium' },
      grep: /@mobile/,
    },
    {
      name: 'mobile-pixel-7',
      use: { ...devices['Pixel 7'], browserName: 'chromium' },
      grep: /@mobile/,
    },
    {
      name: 'tablet-ipad-pro-11',
      use: { ...devices['iPad Pro 11'], browserName: 'chromium' },
      grep: /@mobile/,
    },
  ],
  webServer: [
    {
      // Backend API (FastAPI + SQLite, dev settings)
      // Prefer the local venv; fall back to the system python (CI).
      command:
        'if [ -x .venv/bin/uvicorn ]; then .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000; else python -m uvicorn app.main:app --host 127.0.0.1 --port 8000; fi',
      cwd: '../backend',
      url: 'http://127.0.0.1:8000/health',
      reuseExistingServer: !process.env.CI,
      timeout: 60_000,
    },
    {
      // Frontend dev server (proxies /api → :8000). Bind to IPv4 explicitly
      // so Playwright's 127.0.0.1 health poll succeeds on CI runners (where
      // vite's default `localhost` may resolve to ::1).
      command: 'npx vite --port 5173 --strictPort --host 127.0.0.1',
      cwd: '.',
      url: 'http://127.0.0.1:5173',
      reuseExistingServer: !process.env.CI,
      timeout: 120_000,
    },
  ],
})
