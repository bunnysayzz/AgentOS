import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuthStore } from '@/stores/authStore'
import { useHasHydrated } from './ProtectedRoute'

/**
 * Login-only route guard for account/security pages (Settings, API Keys,
 * Secrets, Providers).
 *
 * Unlike ProtectedRoute - which deliberately lets guests browse the product
 * - these pages own user-specific data and must not render without a
 * session. Guests are sent to /login with the intended destination in the
 * `next` query param (plus a one-line reason, e.g. "Secrets need an
 * account"), so signing in lands them back where they started and they
 * know why they were asked to sign in. `redirect` is still accepted by
 * Login for back-compat (Gallery links to /login?redirect=/gallery).
 */
const ROUTE_REASONS: { match: (path: string) => boolean; reason: string }[] = [
  { match: (p) => p.startsWith('/secrets'), reason: 'Secrets need an account' },
  { match: (p) => p.startsWith('/providers'), reason: 'Provider keys need an account' },
  { match: (p) => p.startsWith('/api-keys'), reason: 'API keys need an account' },
  { match: (p) => p.startsWith('/budget'), reason: 'Budget settings need an account' },
  { match: (p) => p.startsWith('/webhook-debugger'), reason: 'Webhooks need an account' },
  { match: (p) => p.startsWith('/iac'), reason: 'Infrastructure as code needs an account' },
  { match: (p) => p.startsWith('/evaluations'), reason: 'Evaluations need an account' },
  { match: (p) => p.startsWith('/ab-testing'), reason: 'A/B test config needs an account' },
  { match: (p) => p.startsWith('/profile'), reason: 'Your profile needs an account' },
  { match: (p) => p.startsWith('/settings'), reason: 'Settings need an account' },
  { match: (p) => p.startsWith('/admin'), reason: 'Admin settings need an admin account' },
]

function reasonFor(path: string): string {
  return ROUTE_REASONS.find((r) => r.match(path))?.reason ?? 'Sign in to continue'
}

export default function RequireAuth() {
  const hydrated = useHasHydrated()
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const location = useLocation()

  if (!hydrated) {
    // Session may still be restoring from storage - never redirect on a
    // guess. (ProtectedRoute already shows this spinner, but RequireAuth
    // stays safe on its own too.)
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950">
        <div className="flex flex-col items-center gap-3">
          <div className="w-8 h-8 border-2 border-primary-500 border-t-transparent rounded-full animate-spin" />
          <p className="text-surface-400 text-sm">Loading...</p>
        </div>
      </div>
    )
  }

  if (!isAuthenticated) {
    const target = encodeURIComponent(location.pathname + location.search)
    const reason = encodeURIComponent(reasonFor(location.pathname))
    return <Navigate to={`/login?next=${target}&reason=${reason}`} replace />
  }

  return <Outlet />
}
