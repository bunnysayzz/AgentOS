import base from './playwright.config'
import { defineConfig } from '@playwright/test'

// Responsive BYOK spec on a scratch port: the default 5173 is often held
// by another worker's dev server. Backend stays on :8000 (free), which
// the vite proxy and the spec's API calls already target. Not for CI.
const servers = Array.isArray(base.webServer) ? base.webServer : [base.webServer]

export default defineConfig({
  ...base,
  use: {
    ...base.use,
    baseURL: 'http://127.0.0.1:5174',
  },
  webServer: servers.map((server) =>
    server.cwd === '.'
      ? {
          ...server,
          command: 'npx vite --port 5174 --strictPort --host 127.0.0.1',
          url: 'http://127.0.0.1:5174',
        }
      : server,
  ),
})
