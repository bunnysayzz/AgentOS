import { Suspense, useEffect } from 'react'
import { Link, Outlet, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import Sidebar from './Sidebar'
import ToastContainer from './Toast'
import ConfirmDialog from './ConfirmDialog'
import ErrorBoundary from './ErrorBoundary'
import CommandPalette from './CommandPalette'
import ShortcutsHelp from './ShortcutsHelp'
import { RouteSkeleton, routeTitleLabel } from './Skeleton'
import { useUIStore } from '@/stores/uiStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useWorkspaces } from '@/api/workspaces'
import { useIsGuest } from '@/utils/guest'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import { fetchSetupStatus } from '@/services/demo'
import { instanceName } from '@/utils/setupFlags'
import { pickDefaultWorkspace } from '@/utils/defaultWorkspace'
import { cn } from '@/utils/cn'
import { MenuIcon, SunIcon, MoonIcon } from '@/components/Icons'
import { keys } from '@/api/keys'
import api from '@/services/api'

export default function Layout() {
  const collapsed = useUIStore((s) => s.sidebarCollapsed)
  const setMobileSidebarOpen = useUIStore((s) => s.setMobileSidebarOpen)
  const theme = useUIStore((s) => s.theme)
  const toggleTheme = useUIStore((s) => s.toggleTheme)
  const location = useLocation()
  // The workflow canvas is a tab of the workflow detail page (and the
  // default tab, so no ?tab= param means canvas). Used below to keep
  // the floating theme toggle off the canvas minimap.
  const canvasTabParam = new URLSearchParams(location.search).get('tab')
  const isCanvasTab =
    /\/workflows\/[^/]+$/.test(location.pathname) && (canvasTabParam === null || canvasTabParam === 'canvas')
  const { selectedWorkspaceId, setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()

  // Signed-in default: the user's own workspace, never the demo. A
  // persisted selection can point at a workspace that no longer exists
  // (deleted, or a demo id carried over from a guest session) - heal
  // it to the default instead of showing that phantom's zeros. There
  // is no keep-rule for a demo selection anymore: a signed-in user
  // never stays on the demo, however the selection got there. The
  // demo is guest-only, so a signed-in render never fetches it.
  // Guests have no workspace list (GET /workspaces is signed-in
  // only), so the hook below is skipped for them.
  const { data: workspaces } = useWorkspaces()

  // The public demo workspace, guest-only: guests live in it. A
  // signed-in user never sees it, so the hook never fetches it for
  // them. One cached query (key keys.demoWorkspace) serves every
  // surface.
  const { data: demoWorkspace } = useDemoWorkspace()

  useEffect(() => {
    if (isGuest) return
    const list: { id: string; name: string; is_demo?: boolean }[] = Array.isArray(workspaces) ? workspaces : []
    if (list.length === 0) return
    const target = pickDefaultWorkspace(list)
    if (!target) return
    if (!selectedWorkspaceId) {
      setSelectedWorkspace(target.id, 'signed-in')
      return
    }
    const own = list.some((ws) => ws.id === selectedWorkspaceId)
    if (!own) {
      setSelectedWorkspace(target.id, 'signed-in')
    }
  }, [isGuest, workspaces, selectedWorkspaceId, setSelectedWorkspace])

  // Guests read the public demo workspace: fetch it (first visit seeds it
  // server-side) and select it, so workspace-scoped pages render demo
  // content instead of the "Select a workspace" gate. The selection is
  // enforced, not just filled when empty: a persisted "Personal" id
  // survives a session expiring (the timeout path clears the auth, not
  // the workspace store), and a persisted demo id goes stale every hour
  // when the reset rotates it. Either stale id used to strand the guest
  // on "Workspace not found" with the selector showing a workspace a
  // guest does not have. There is no third state for guests: demo
  // content, or the login wall.
  useEffect(() => {
    if (isGuest && demoWorkspace && selectedWorkspaceId !== demoWorkspace.id) {
      setSelectedWorkspace(demoWorkspace.id, 'guest')
    }
  }, [isGuest, demoWorkspace, selectedWorkspaceId, setSelectedWorkspace])

  // Initialize theme class on mount
  useEffect(() => {
    const stored = useUIStore.getState().theme
    document.documentElement.classList.toggle('light', stored === 'light')
    document.documentElement.classList.toggle('dark', stored === 'dark')
  }, [])

  // Scroll to top on route change
  useEffect(() => {
    window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior })
  }, [location.pathname])

  // Instance brand from setup status (name from Admin Settings).
  const { data: setupStatus } = useQuery({
    queryKey: keys.setupStatus,
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const brand = instanceName(setupStatus)

  // App-wide deletion banner (batch 12): a scheduled account deletion
  // shows on every page, not only in Settings, with the cancel path.
  const { data: securityStatus } = useQuery({
    queryKey: keys.securityStatusBanner,
    queryFn: () => api.get('/users/me/security-status').then((r) => r.data),
    enabled: !isGuest,
    retry: false,
    staleTime: 60_000,
  })
  const deletion = securityStatus?.deletion as
    | { execute_after: string }
    | null
    | undefined

  // Per-route document titles so tabs and history stay meaningful.
  // The map lives in Skeleton.tsx and is shared with the loading
  // skeleton label: one system, pages set no title of their own.
  useEffect(() => {
    const label = routeTitleLabel(location.pathname)
    document.title = label ? `${label} · ${brand}` : brand
  }, [location.pathname, brand])

  return (
    <ErrorBoundary>
    {/* One source of truth for the sidebar width: the sidebar and the
        main margin both read --sidebar-width, so they can never drift
        apart and put content under the sidebar. The shadcn/ui Sidebar
        pattern: the inset moves with the sidebar, children need no
        offset of their own. */}
    <div className="min-h-screen text-surface-100" style={{ '--sidebar-width': collapsed ? '4rem' : '15rem' } as React.CSSProperties}>
      {/* Ambient stage - fixed radial glows + film grain (AgentOS look).
          The wrapper above must stay transparent (no bg-*) so the negative-
          z stage shows through; body supplies the base background. */}
      <div className="stage" aria-hidden />
      <div className="grain hidden sm:block" aria-hidden />
      <Sidebar />

      {/* Mobile menu button */}
      <button
        onClick={() => setMobileSidebarOpen(true)}
        className="fixed top-4 left-4 z-20 md:hidden w-9 h-9 rounded-xl bg-surface-900 border border-surface-700/30 flex items-center justify-center text-surface-400 hover:text-surface-200 hover:bg-surface-800 transition-all duration-200"
        aria-label="Open sidebar"
      >
        <MenuIcon size={18} />
      </button>

      <main className={cn(
        'min-h-screen min-w-0 transition-[margin] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)]',
        'md:ml-[var(--sidebar-width)]',
        'pt-14 md:pt-0',
      )}>
        {/* Content caps at 1280px and stays centered. Form-style pages
              (Settings, Invites, Privacy, Terms) use max-w-3xl (768px)
              instead, on purpose: long forms stay readable at one width. */}
        <div
          className={cn(
            'mx-auto px-4 sm:px-6 py-4 sm:py-6',
            // The workflow canvas is a workspace, not a reading page:
            // the 1280px cap plus wide padding starved it at narrow
            // desktop widths and pushed the sidebar edge off screen.
            // Canvas pages get the full column with tighter padding.
            isCanvasTab
              ? 'max-w-[1600px] lg:px-6 lg:py-5'
              : 'max-w-[1280px] lg:px-8 lg:py-8',
          )}
        >
          {/* Page transitions - enter fade only, no exit animation.
              The old AnimatePresence mode="popLayout" popped the leaving
              page out of flow with a frozen position snapshot: any layout
              change during the exit (resize, sidebar collapse) left the
              whole page rendered under the sidebar, and a stuck exit left
              a black main area until reload. Pages now swap in place and
              fade in, so no frame can ever sit under the sidebar. */}
          {/* The boundary is keyed by pathname, so a navigation mounts
              a fresh boundary and its fallback shows at once: with one
              shared boundary the transition kept the old page on screen
              until the new chunk arrived, and the URL already said
              /prompts while the main area still showed the dashboard. */}
          {/* No fade-in from opacity 0: a navigation that starts
              invisible reads as stuck and delays the click feedback.
              Content (or its skeleton) paints in the first frame. */}
          {deletion && (
            <div className="mb-4 rounded-xl border border-red-500/30 bg-red-500/10 px-4 py-3 text-sm text-surface-200" role="alert">
              Account deletion is scheduled for{' '}
              {new Date(deletion.execute_after).toLocaleDateString()}.{' '}
              <Link to="/settings?tab=security" className="text-primary-300 underline">
                Cancel deletion in Settings
              </Link>{' '}
              to keep your account.
            </div>
          )}
          <Suspense key={location.pathname} fallback={<RouteSkeleton pathname={location.pathname} />}>
            <Outlet />
          </Suspense>
        </div>
      </main>

      {/* Floating theme toggle - bottom-right corner. Hidden on the
          canvas tab: the canvas is the default workflow tab and its
          minimap sits in the same corner, so the toggle covered it. */}
      {!isCanvasTab && (
      <button
        onClick={toggleTheme}
        className="fixed bottom-6 right-6 z-50 w-11 h-11 rounded-full bg-surface-800 border border-surface-700/30 flex items-center justify-center text-surface-400 hover:text-surface-200 hover:bg-surface-700 shadow-lg hover:shadow-xl transition-all duration-200 active:scale-95"
        aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        title={theme === 'dark' ? 'Light mode' : 'Dark mode'}
      >
        {theme === 'dark' ? <SunIcon size={18} /> : <MoonIcon size={18} />}
      </button>
      )}

      {/* Global overlays */}
      <ToastContainer />
      <ConfirmDialog />
      <CommandPalette />
      <ShortcutsHelp />
    </div>
    </ErrorBoundary>
  )
}
