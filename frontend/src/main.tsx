import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { QueryClientProvider } from '@tanstack/react-query'
import * as Sentry from '@sentry/react'
import App from './App'
import ErrorBoundary from '@/components/ErrorBoundary'
import { queryClient } from '@/query/client'
import { attachAuthStateSync } from '@/services/firebase'
import { isLocalMode } from '@/utils/localMode'
import { applyThemeClass, useUIStore } from '@/stores/uiStore'
import './index.css'

// ─── Error tracking (env-gated) ────────────────────────────────────────
// Set VITE_SENTRY_DSN to enable crash reporting. Without it, this is a
// complete no-op - local dev and CI are untouched.
const sentryDsn = import.meta.env.VITE_SENTRY_DSN as string | undefined
if (sentryDsn) {
  Sentry.init({
    dsn: sentryDsn,
    environment: import.meta.env.PROD ? 'production' : 'development',
    tracesSampleRate: 0.1,
    // Never send auth tokens or API keys. Sentry v11 removed
    // sendDefaultPii and collects more by default, so pin the old
    // restrictive baseline explicitly, category by category.
    dataCollection: {
      userInfo: false,
      cookies: false,
      httpHeaders: {
        request: { deny: ['forwarded', '-ip', 'remote-', 'via', '-user', 'authorization', 'cookie'] },
        response: { deny: ['forwarded', '-ip', 'remote-', 'via', '-user', 'set-cookie'] },
      },
      httpBodies: [],
      urlQueryParams: { deny: ['forwarded', '-ip', 'remote-', 'via', '-user', 'token', 'key'] },
      genAI: { inputs: false, outputs: false },
      databaseQueryData: false,
      queues: false,
      graphQL: { document: false, variables: false },
    },
  })
}

// ─── Privacy-friendly analytics (env-gated) ───────────────────────────
// Set VITE_ANALYTICS_URL (e.g. your Plausible/Umami instance script URL) to
// enable pageview tracking. Cookies-free by design - no consent banner
// needed in most EU interpretations when the provider is cookie-less.
const analyticsUrl = import.meta.env.VITE_ANALYTICS_URL as string | undefined
if (analyticsUrl) {
  const s = document.createElement('script')
  s.defer = true
  s.src = analyticsUrl
  document.head.appendChild(s)
}

// Firebase Auth is the single source of truth for sessions: reconcile the
// persisted store at boot and keep it in sync across tabs (sign-out in one
// tab signs out everywhere). No-op when Firebase isn't configured. Skipped
// entirely in local mode (VITE_LOCAL_MODE=1), where the store already holds
// the constant local user and there is no Firebase session to sync.
if (!isLocalMode()) attachAuthStateSync()

// Theme before first paint, on every route (#441): the 404 and
// public pages sit outside Layout, which used to be the only place
// applying the persisted light/dark class.
applyThemeClass(useUIStore.getState().theme)

// The shared client lives in @/query/client: proper stale/gc times,
// retries, and a persisted cache for lists and counts, so navigation
// renders from cache instead of flashing skeletons.

// The root ErrorBoundary is the last line of defence: before it, a render
// error anywhere outside Layout's own boundary (app-level watchers, route
// guards, public pages, a failed lazy chunk) unmounted the whole React
// tree and left a blank black page with no way back. Now it renders an
// error card with Try again and Reload instead. Layout keeps its own
// boundary for page-level errors; App adds one more keyed to the route.
ReactDOM.createRoot(document.getElementById('root')!).render(
  <ErrorBoundary>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </ErrorBoundary>,
)
