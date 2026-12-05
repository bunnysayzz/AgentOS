import { Suspense, useEffect } from 'react'
import { Outlet, useLocation } from 'react-router-dom'
import { motion } from 'framer-motion'
import { useQuery } from '@tanstack/react-query'
import Sidebar from './Sidebar'
import ToastContainer from './Toast'
import ConfirmDialog from './ConfirmDialog'
import ErrorBoundary from './ErrorBoundary'
import CommandPalette from './CommandPalette'
import GuestBanner from './GuestBanner'
import { SkeletonPage } from './Skeleton'
import { useUIStore } from '@/stores/uiStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useIsGuest } from '@/utils/guest'
import { fetchDemoWorkspace } from '@/services/demo'
import { fetchSetupStatus } from '@/services/demo'
import { instanceName } from '@/utils/setupFlags'
import { pickDefaultWorkspace } from '@/utils/defaultWorkspace'
import api from '@/services/api'
import { cn } from '@/utils/cn'
import { MenuIcon, SunIcon, MoonIcon } from '@/components/Icons'

export default function Layout() {
  const collapsed = useUIStore((s) => s.sidebarCollapsed)
  const setMobileSidebarOpen = useUIStore((s) => s.setMobileSidebarOpen)
  const theme = useUIStore((s) => s.theme)
  const toggleTheme = useUIStore((s) => s.toggleTheme)
  const location = useLocation()
  const { selectedWorkspaceId, selectedWorkspaceMode, setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()

  // Signed-in default: the user's own workspace, never the demo. A
  // persisted selection can point at a workspace that no longer exists
  // (deleted, or the public demo workspace after its hourly reset rotated
  // its id) - heal it to the default instead of showing that phantom's
  // zeros. A demo selection is only kept when it was picked while
  // signed in (mode 'signed-in'): a demo id stored while a guest, or
  // stored before the mode tag existed, is stale for a signed-in user,
  // not an explicit choice. That distinction is what the re-test caught:
  // a returning signed-in session never flips auth, so AuthModeReset
  // never clears, and the old keep-rule held the carried-over demo
  // selection forever. Guests have no workspace list (GET /workspaces
  // is signed-in only), so the query below is skipped for them.
  const { data: workspaces } = useQuery({
    queryKey: ['workspaces'],
    queryFn: () => api.get('/workspaces/').then((r) => r.data),
    retry: 1,
    enabled: !isGuest,
  })

  // The public demo workspace, for both modes: guests live in it, and
  // signed-in users need its id to tell an explicit demo selection apart
  // from a stale persisted one. One cached query (key ['demo-workspace'])
  // serves every surface; the switcher needs it to offer the badged demo
  // option. Demo content itself stays guest-only (see Dashboard).
  const { data: demoWorkspace } = useQuery({
    queryKey: ['demo-workspace'],
    queryFn: fetchDemoWorkspace,
    retry: 1,
    staleTime: 5 * 60_000,
  })

  useEffect(() => {
    if (isGuest) return
    const list: { id: string; name: string; is_demo?: boolean }[] = Array.isArray(workspaces) ? workspaces : []
    if (list.length === 0) return
    const target = pickDefaultWorkspace(list)
    if (!target) return
    if (!selectedWorkspaceId) {
      setSelectedWorkspace(target.id, target.name, 'signed-in')
      return
    }
    const own = list.some((ws) => ws.id === selectedWorkspaceId)
    const onDemo =
      selectedWorkspaceMode === 'signed-in' && demoWorkspace?.id === selectedWorkspaceId
    if (!own && !onDemo) {
      setSelectedWorkspace(target.id, target.name, 'signed-in')
    }
  }, [isGuest, workspaces, demoWorkspace, selectedWorkspaceId, selectedWorkspaceMode, setSelectedWorkspace])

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
      setSelectedWorkspace(demoWorkspace.id, demoWorkspace.name, 'guest')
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
    queryKey: ['setup-status'],
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const brand = instanceName(setupStatus)

  // Per-route document titles so tabs and history stay meaningful.
  useEffect(() => {
    const TITLES: Record<string, string> = {
      dashboard: 'Dashboard', workspaces: 'Workspaces', agents: 'Agents',
      gallery: 'Gallery', workflows: 'Workflows', tools: 'Tools',
      prompts: 'Prompts', secrets: 'Secrets', artifacts: 'Artifacts',
      memory: 'Memory', telemetry: 'Telemetry', graphs: 'Execution Graphs',
      mcp: 'MCP', providers: 'Providers', 'api-keys': 'API Keys',
      playground: 'Playground', budget: 'Budget', 'webhook-debugger': 'Webhook Debugger',
      evaluations: 'Evaluations', 'ab-testing': 'A/B Testing', iac: 'Infrastructure',
      profile: 'Profile', login: 'Sign in', register: 'Create account',
    }
    const segments = location.pathname.split('/').filter(Boolean)
    let label = ''
    for (const seg of segments) if (TITLES[seg]) label = TITLES[seg]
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
        className="fixed top-4 left-4 z-20 md:hidden w-9 h-9 rounded-xl bg-surface-900/90 backdrop-blur-xl border border-surface-700/30 flex items-center justify-center text-surface-400 hover:text-surface-200 hover:bg-surface-800 transition-all duration-200"
        aria-label="Open sidebar"
      >
        <MenuIcon size={18} />
      </button>

      <main className={cn(
        'min-h-screen transition-[margin] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)]',
        'md:ml-[var(--sidebar-width)]',
        'pt-14 md:pt-0',
      )}>
        {/* Content caps at 1280px and stays centered. */}
        <div className="max-w-[1280px] mx-auto px-4 sm:px-6 lg:px-8 py-4 sm:py-6 lg:py-8">
          {/* One persistent banner on every guest-readable page. */}
          {isGuest && <GuestBanner />}
          {/* Page transitions - enter fade only, no exit animation.
              The old AnimatePresence mode="popLayout" popped the leaving
              page out of flow with a frozen position snapshot: any layout
              change during the exit (resize, sidebar collapse) left the
              whole page rendered under the sidebar, and a stuck exit left
              a black main area until reload. Pages now swap in place and
              fade in, so no frame can ever sit under the sidebar. */}
          <motion.div
            key={location.pathname}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ duration: 0.15, ease: 'easeOut' }}
          >
            <Suspense fallback={<SkeletonPage />}>
              <Outlet />
            </Suspense>
          </motion.div>
        </div>
      </main>

      {/* Floating theme toggle - bottom-right corner */}
      <button
        onClick={toggleTheme}
        className="fixed bottom-6 right-6 z-50 w-11 h-11 rounded-full bg-surface-800/90 backdrop-blur-xl border border-surface-700/30 flex items-center justify-center text-surface-400 hover:text-surface-200 hover:bg-surface-700 shadow-lg hover:shadow-xl transition-all duration-200 active:scale-95"
        aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        title={theme === 'dark' ? 'Light mode' : 'Dark mode'}
      >
        {theme === 'dark' ? <SunIcon size={18} /> : <MoonIcon size={18} />}
      </button>

      {/* Global overlays */}
      <ToastContainer />
      <ConfirmDialog />
      <CommandPalette />
    </div>
    </ErrorBoundary>
  )
}
