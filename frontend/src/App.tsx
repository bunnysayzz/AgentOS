import { lazy, Suspense, useEffect } from 'react'
import type { ReactNode } from 'react'
import { Routes, Route, Navigate, useLocation, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import Layout from '@/components/Layout'
import ErrorBoundary from '@/components/ErrorBoundary'
import ProtectedRoute from '@/components/ProtectedRoute'
import RequireAuth from '@/components/RequireAuth'
import { LogoIcon } from '@/components/Icons'
import { isLocalMode } from '@/utils/localMode'
import { fetchSetupStatus } from '@/services/demo'
import { useAuthStore } from '@/stores/authStore'
import AuthModeReset from '@/components/AuthModeReset'
import { firebaseSignOut, firebaseAuth } from '@/services/firebase'
import { keys } from '@/api/keys'

// App-level session cap (session_timeout_hours deployment setting):
// Firebase tokens refresh hourly underneath, but a sign-in only stays
// valid for N hours from sign-in time. Checked on navigation and once a
// minute; on expiry the store is cleared and Firebase signs out, so the
// next route hits the login wall.
function SessionTimeoutWatcher() {
  const location = useLocation()
  const { data } = useQuery({
    queryKey: keys.setupStatus,
    queryFn: fetchSetupStatus,
    staleTime: 60_000,
    retry: false,
  })
  useEffect(() => {
    if (isLocalMode()) return
    const timeoutHours = data?.session_timeout_hours
    if (!(timeoutHours && timeoutHours > 0)) return
    const check = () => {
      if (useAuthStore.getState().checkSessionTimeout(timeoutHours)) {
        void firebaseSignOut(firebaseAuth).catch(() => {})
      }
    }
    check()
    const id = window.setInterval(check, 60_000)
    return () => window.clearInterval(id)
  }, [data?.session_timeout_hours, location.pathname])
  return null
}

// Visible loading state for lazy route chunks. The public routes (login,
// setup, …) sit outside Layout, which is the only Suspense boundary in
// the app - while their chunk downloads they rendered nothing at all, a
// bare black page on a slow first load (cold dyno). This fallback keeps
// a logo + spinner + text on screen instead.
function RouteLoading() {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center gap-4 bg-surface-950">
      <LogoIcon size={32} />
      <div className="flex items-center gap-3 text-surface-400">
        <div className="w-5 h-5 border-2 border-surface-700 border-t-primary-400 rounded-full animate-spin" />
        <span className="text-sm">Loading…</span>
      </div>
    </div>
  )
}

// Route-level code splitting: each page ships in its own chunk and loads on
// first visit, so the initial bundle stays small. The shell (Layout,
// Sidebar, auth guards) stays eager.
const Login = lazy(() => import('@/pages/Login'))
const Register = lazy(() => import('@/pages/Register'))
const VerifyEmail = lazy(() => import('@/pages/VerifyEmail'))
const ForgotPassword = lazy(() => import('@/pages/ForgotPassword'))
const Dashboard = lazy(() => import('@/pages/Dashboard'))
const Workspaces = lazy(() => import('@/pages/Workspaces'))
const WorkspaceDetail = lazy(() => import('@/pages/WorkspaceDetail'))
const Agents = lazy(() => import('@/pages/Agents'))
const AgentDetail = lazy(() => import('@/pages/AgentDetail'))
const Workflows = lazy(() => import('@/pages/Workflows'))
const WorkflowDetail = lazy(() => import('@/pages/WorkflowDetail'))
const WorkflowForm = lazy(() => import('@/pages/WorkflowForm'))
const Tools = lazy(() => import('@/pages/Tools'))
const Prompts = lazy(() => import('@/pages/Prompts'))
const Secrets = lazy(() => import('@/pages/Secrets'))
const Artifacts = lazy(() => import('@/pages/Artifacts'))
const Memory = lazy(() => import('@/pages/Memory'))
const MCPGateway = lazy(() => import('@/pages/MCPGateway'))
const Telemetry = lazy(() => import('@/pages/Telemetry'))
const ExecutionGraphs = lazy(() => import('@/pages/ExecutionGraphs'))
const Providers = lazy(() => import('@/pages/Providers'))
const KeysSecrets = lazy(() => import('@/pages/KeysSecrets'))
const Terms = lazy(() => import('@/pages/Terms'))
const Privacy = lazy(() => import('@/pages/Privacy'))
const Gallery = lazy(() => import('@/pages/Gallery'))
const Budget = lazy(() => import('@/pages/Budget'))
const WebhookDebugger = lazy(() => import('@/pages/WebhookDebugger'))
const Evaluations = lazy(() => import('@/pages/Evaluations'))
const ABTesting = lazy(() => import('@/pages/ABTesting'))
const Admin = lazy(() => import('@/pages/Admin'))
const IaC = lazy(() => import('@/pages/IaC'))
const Setup = lazy(() => import('@/pages/Setup'))
const InviteAccept = lazy(() => import('@/pages/InviteAccept'))
const Invites = lazy(() => import('@/pages/Invites'))
const Orchestrators = lazy(() => import('@/pages/Orchestrators'))
const Teams = lazy(() => import('@/pages/Teams'))
const Playground = lazy(() => import('@/pages/Playground'))
const Settings = lazy(() => import('@/pages/Settings'))

// Route chunks load on demand only. An eager preload used to fetch all
// 27 page chunks at boot (1.62 MB JS, WorkflowDetail alone 276 KB of
// React Flow), so first paint waited on code the user might never open.
// Lazy routes + Suspense already handle the load; navigation preloads
// nothing up front. If a route ever needs warming, preload that one
// chunk on hover or idle, never the whole app.

// Account & security pages - require a signed-in user in shared mode.
// Guests are redirected to /login?redirect=<target> and return after auth.
// In local mode (VITE_LOCAL_MODE=1) the backend serves a synthetic local
// user with no token, so these render under ProtectedRoute only, with no
// RequireAuth gate. Single list, rendered gated or ungated below.
const ACCOUNT_ROUTES: { path: string; element: ReactNode }[] = [
  // One Settings surface with tabs (profile, security, api-keys).
  // Admin is its own page, not a tab. The old URLs stay as aliases
  // that land on the right tab.
  { path: '/settings', element: <Settings /> },
  { path: '/admin', element: <Admin /> },
  { path: '/profile', element: <Navigate to="/settings?tab=profile" replace /> },
  { path: '/api-keys', element: <Navigate to="/settings?tab=api-keys" replace /> },
  { path: '/secrets', element: <Secrets /> },
  { path: '/workspaces/:workspaceId/secrets', element: <Secrets /> },
  { path: '/keys', element: <KeysSecrets /> },
  { path: '/workspaces/:workspaceId/keys', element: <KeysSecrets /> },
  { path: '/providers', element: <Providers /> },
  { path: '/budget', element: <Budget /> },
  { path: '/webhook-debugger', element: <WebhookDebugger /> },
  { path: '/evaluations', element: <Evaluations /> },
  { path: '/workspaces/:workspaceId/evaluations', element: <Evaluations /> },
  { path: '/ab-testing', element: <ABTesting /> },
  { path: '/workspaces/:workspaceId/ab-testing', element: <ABTesting /> },
  { path: '/iac', element: <IaC /> },
  { path: '/workspaces/:workspaceId/iac', element: <IaC /> },
  { path: '/admin/settings', element: <Navigate to="/admin" replace /> },
]

// Fail-closed first-run gate (client side of the server 409): in
// first-admin mode with setup incomplete, every route goes to /setup until
// setup finishes. Local mode is exempt (no accounts, no setup).
function SetupRedirect() {
  const location = useLocation()
  const navigate = useNavigate()
  const { data } = useQuery({
    queryKey: keys.setupStatus,
    queryFn: fetchSetupStatus,
    staleTime: 60_000,
    retry: false,
  })
  useEffect(() => {
    if (isLocalMode() || !data) return
    if (data.setup_required && location.pathname !== '/setup') {
      navigate('/setup', { replace: true })
    }
    // No redirect away from /setup when setup is done: Setup.tsx renders
    // its own "Setup is already complete" panel with a dashboard link.
    // Redirecting here yanked visitors off the page before that panel
    // could render, so /setup looked like a black screen that bounced.
  }, [data, location.pathname, navigate])
  return null
}

function App() {
  const location = useLocation()
  return (
    // App-level boundary, reset on navigation: before it, the only
    // boundary in the app lived inside Layout, so a render error in the
    // watchers above, the route guards, a public page, or a failed lazy
    // chunk import unmounted the whole tree and left a blank black page.
    // A failed chunk import is not caught by Suspense, only by a
    // boundary, so this is also what saves a navigation that loads a
    // stale chunk after a deploy. main.tsx adds one more boundary
    // outside the router as the last net.
    <ErrorBoundary resetKey={location.pathname}>
      <SetupRedirect />
      <SessionTimeoutWatcher />
      <AuthModeReset />
      <Suspense fallback={<RouteLoading />}>
      <Routes>
        {/* Public routes */}
        <Route path="/setup" element={<Setup />} />
        {/* Public routes */}
        {isLocalMode() ? (
          // Local mode has no sign-in: auth pages redirect to the dashboard.
          // The Login/Register/VerifyEmail/ForgotPassword files stay in the
          // repo for shared mode - they are just unreachable here.
          <>
            <Route path="/login" element={<Navigate to="/" replace />} />
            <Route path="/register" element={<Navigate to="/" replace />} />
            <Route path="/verify-email" element={<Navigate to="/" replace />} />
            <Route path="/forgot-password" element={<Navigate to="/" replace />} />
          </>
        ) : (
          <>
            <Route path="/login" element={<Login />} />
            <Route path="/register" element={<Register />} />
            <Route path="/verify-email" element={<VerifyEmail />} />
            <Route path="/forgot-password" element={<ForgotPassword />} />
          </>
        )}
        <Route path="/terms" element={<Terms />} />
        <Route path="/privacy" element={<Privacy />} />
        <Route path="/workflows/:id/form" element={<WorkflowForm />} />
        {/* The demo is the guest dashboard at /; bare /demo used to hit the
            React 404 page because no such route existed. */}
        <Route path="/demo" element={<Navigate to="/" replace />} />

        {/* Protected routes */}
        <Route element={<ProtectedRoute />}>
          <Route element={<Layout />}>
            <Route path="/" element={<Dashboard />} />
            <Route path="/dashboard" element={<Dashboard />} />
            <Route path="/invite/:token" element={<InviteAccept />} />
            <Route path="/invites" element={<Invites />} />
            <Route path="/workspaces" element={<Workspaces />} />
            <Route path="/workspaces/:workspaceId" element={<WorkspaceDetail />} />
            <Route path="/workspaces/:workspaceId/agents" element={<Agents />} />
            <Route path="/workspaces/:workspaceId/workflows" element={<Workflows />} />
            <Route path="/workspaces/:workspaceId/workflows/:id" element={<WorkflowDetail />} />
            <Route path="/workspaces/:workspaceId/tools" element={<Tools />} />
            <Route path="/workspaces/:workspaceId/prompts" element={<Prompts />} />
            <Route path="/workspaces/:workspaceId/artifacts" element={<Artifacts />} />
            <Route path="/workspaces/:workspaceId/memory" element={<Memory />} />
            <Route path="/workspaces/:workspaceId/telemetry" element={<Telemetry />} />
            <Route path="/workspaces/:workspaceId/graphs" element={<ExecutionGraphs />} />
            <Route path="/agents" element={<Agents />} />
            <Route path="/agents/:id" element={<AgentDetail />} />
            <Route path="/teams" element={<Teams />} />
            <Route path="/playground" element={<Playground />} />
            <Route path="/workspaces/:workspaceId/teams" element={<Teams />} />
            <Route path="/orchestrators" element={<Orchestrators />} />
            <Route path="/workspaces/:workspaceId/orchestrators" element={<Orchestrators />} />
            <Route path="/workspaces/:workspaceId/agents/:id" element={<AgentDetail />} />
            <Route path="/workflows" element={<Workflows />} />
            <Route path="/workflows/:id" element={<WorkflowDetail />} />
            <Route path="/tools" element={<Tools />} />
            <Route path="/prompts" element={<Prompts />} />
            <Route path="/artifacts" element={<Artifacts />} />
            <Route path="/memory" element={<Memory />} />
            <Route path="/gallery" element={<Gallery />} />
            <Route path="/mcp" element={<MCPGateway />} />
            <Route path="/telemetry" element={<Telemetry />} />
            <Route path="/graphs" element={<ExecutionGraphs />} />

            {/* Account & security pages - RequireAuth in shared mode only.
                In local mode they render ungated: the local user is already
                signed in, so no login redirect can ever fire here. */}
            {isLocalMode() ? (
              ACCOUNT_ROUTES.map((r) => <Route key={r.path} path={r.path} element={r.element} />)
            ) : (
              <Route element={<RequireAuth />}>
                {ACCOUNT_ROUTES.map((r) => <Route key={r.path} path={r.path} element={r.element} />)}
              </Route>
            )}
          </Route>
        </Route>

        {/* 404 */}
        <Route
          path="*"
          element={
            <div className="relative min-h-screen flex flex-col items-center justify-center gap-5 overflow-hidden">
              <div className="stage" aria-hidden />
              <div className="text-center space-y-3">
                <p className="text-[13px] font-mono uppercase tracking-[0.35em] text-primary-400">Error 404</p>
                <h1 className="text-6xl sm:text-7xl font-bold tracking-tight bg-gradient-to-b from-surface-100 to-surface-500 bg-clip-text text-transparent">
                  Page not found
                </h1>
                <p className="text-surface-500 text-base max-w-md mx-auto">
                  The page you're looking for doesn't exist or was moved. Check the sidebar for a live section.
                </p>
              </div>
              <div className="flex items-center gap-3">
                <a href="/" className="btn-primary">Go to dashboard</a>
                <button onClick={() => window.history.back()} className="btn-secondary">Go back</button>
              </div>
            </div>
          }
        />
      </Routes>
      </Suspense>
    </ErrorBoundary>
  )
}

export default App
