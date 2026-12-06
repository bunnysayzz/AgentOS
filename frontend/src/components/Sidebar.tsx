import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { cn } from '@/utils/cn'
import { ActivityIcon, ArchiveIcon, BarChart3Icon, BotIcon, BrainIcon, ChevronLeftIcon, ChevronRightIcon, CpuIcon, DashboardIcon, FileTextIcon, GitBranchIcon, GlobeIcon, KeyIcon, LogInIcon, LogoIcon, LogOutIcon, PlayIcon, PlusIcon, ServerIcon, SettingsIcon, TrendingUpIcon, UserPlusIcon, UsersIcon, WrenchIcon, XIcon, CheckIcon, ChevronDownIcon, WalletIcon, WebhookIcon } from '@/components/Icons'
import type { IconProps } from '@/components/Icons'
import { useAuthStore } from '@/stores/authStore'
import { useUIStore } from '@/stores/uiStore'
import { isLocalMode } from '@/utils/localMode'
import { firebaseAuth, firebaseSignOut } from '@/services/firebase'
import { CommandPaletteTrigger } from '@/components/CommandPalette'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import api, { serverLogout } from '@/services/api'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import { useIsGuest } from '@/utils/guest'
import { fetchSetupStatus } from '@/services/demo'
import { instanceName } from '@/utils/setupFlags'

// ─── Navigation, grouped like industry tools (Overview / Build / …) ──

// Small media-query hook (no shared one exists yet): the sidebar is
// off-canvas below md, so this tells us when it is actually on screen.
function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(
    () =>
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia(query).matches,
  )
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const mql = window.matchMedia(query)
    const onChange = () => setMatches(mql.matches)
    mql.addEventListener('change', onChange)
    return () => mql.removeEventListener('change', onChange)
  }, [query])
  return matches
}

const NAV_SECTIONS: { label: string; items: { label: string; path: string; icon: React.FC<IconProps>; signedInOnly?: boolean }[] }[] = [
  {
    label: 'Overview',
    items: [
      { label: 'Dashboard', path: '/dashboard', icon: DashboardIcon },
      { label: 'Invites', path: '/invites', icon: UserPlusIcon },
      { label: 'Gallery', path: '/gallery', icon: GlobeIcon },
    ],
  },
  {
    label: 'Build',
    items: [
      { label: 'Agents', path: '/agents', icon: BotIcon },
      { label: 'Teams', path: '/teams', icon: UsersIcon },
      { label: 'Orchestrators', path: '/orchestrators', icon: GitBranchIcon },
      { label: 'Prompts', path: '/prompts', icon: FileTextIcon },
      { label: 'Tools', path: '/tools', icon: WrenchIcon },
      { label: 'MCP', path: '/mcp', icon: CpuIcon },
    ],
  },
  {
    label: 'Data',
    items: [
      { label: 'Memory', path: '/memory', icon: BrainIcon },
      { label: 'Artifacts', path: '/artifacts', icon: ArchiveIcon },
      { label: 'Graphs', path: '/graphs', icon: GitBranchIcon },
      { label: 'Telemetry', path: '/telemetry', icon: ActivityIcon },
    ],
  },
  {
    label: 'Test & Ship',
    items: [
      { label: 'Playground', path: '/playground', icon: PlayIcon },
      // Sign-in-only pages: guests would only bounce to login after the
      // click, so the entries stay hidden for them instead.
      { label: 'Evaluations', path: '/evaluations', icon: BarChart3Icon, signedInOnly: true },
      { label: 'A/B Testing', path: '/ab-testing', icon: TrendingUpIcon, signedInOnly: true },
      { label: 'Infrastructure', path: '/iac', icon: ServerIcon, signedInOnly: true },
      { label: 'Webhook Debugger', path: '/webhook-debugger', icon: WebhookIcon, signedInOnly: true },
      { label: 'Budget', path: '/budget', icon: WalletIcon, signedInOnly: true },
    ],
  },
  {
    // Profile and API Keys moved into the one Settings page (tabs);
    // Admin Settings is its Admin tab. Providers and Secrets stay
    // here: they are their own surfaces, not settings sections.
    label: 'Access',
    items: [
      { label: 'Providers', path: '/providers', icon: GlobeIcon, signedInOnly: true },
      { label: 'Secrets', path: '/secrets', icon: KeyIcon, signedInOnly: true },
    ],
  },
]

// Workspace switcher embedded in the sidebar (collapsed → chevron only)
function SidebarWorkspaceSwitcher({ collapsed }: { collapsed: boolean }) {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const { selectedWorkspaceId, selectedWorkspaceName, setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()
  // Signed-in only: guests have no workspace list, and firing this as a
  // guest just 401s against an endpoint that can never return data for
  // them. Their only workspace is the demo one, merged in below.
  const { data: workspaces } = useQuery({
    queryKey: ['workspaces'],
    queryFn: () => api.get('/workspaces/').then((r) => r.data),
    enabled: !isGuest,
  })
  // The public demo workspace is not a membership, so GET /workspaces
  // never lists it. Guests have no workspace list, so for them the
  // demo is merged in here as their only workspace. A signed-in user
  // never sees it: the merge is guest-only, and the hook only fetches
  // for guests, so a stale cached demo entry cannot leak into a
  // signed-in list either. Copy first: the query data array is shared
  // cache, and pushing into it would make the demo look like a
  // membership to every reader (Layout's heal check uses membership
  // to tell a stale selection apart from a real one).
  const { data: demoWorkspace } = useDemoWorkspace()
  const list: { id: string; name: string; is_demo?: boolean }[] = [...(Array.isArray(workspaces) ? workspaces : [])]
  if (isGuest && demoWorkspace?.id && !list.some((ws) => ws.id === demoWorkspace.id)) {
    list.push({ id: demoWorkspace.id, name: demoWorkspace.name, is_demo: true })
  }

  // Escape closes the dropdown: same missing key handler as the top-bar
  // switcher - once open it only closed by picking a workspace.
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  if (list.length === 0) return null

  // Switching workspace always lands on that workspace's dashboard,
  // even from another page - never leave the old page behind with the
  // workspace silently changed underneath it.
  const handleSelect = (ws: { id: string; name: string }) => {
    setSelectedWorkspace(ws.id, ws.name, isGuest ? 'guest' : 'signed-in')
    setOpen(false)
    navigate('/')
  }

  return (
    <div className={cn('relative px-2', !collapsed && 'flex items-center gap-1')}>
      <button
        onClick={() => setOpen(!open)}
        className={cn(
          'flex items-center gap-2.5 px-3 py-2 rounded-xl text-sm transition-all duration-200',
          'bg-surface-900/60 border border-surface-700/30 hover:border-surface-600/60 text-surface-200',
          collapsed ? 'w-full justify-center px-1' : 'flex-1 min-w-0',
        )}
        title={selectedWorkspaceName || 'Select workspace'}
      >
        <span className={cn(
          'flex items-center justify-center w-5 h-5 rounded-md text-[10px] font-bold flex-shrink-0',
          'bg-primary-500/15 text-primary-400 border border-primary-500/25',
        )}>
          {(selectedWorkspaceName || 'W').slice(0, 1).toUpperCase()}
        </span>
        {!collapsed && (
          <>
            <span className="flex-1 text-left truncate text-[13px]">
              {selectedWorkspaceName || 'Select workspace'}
            </span>
            <ChevronDownIcon size={13} className="text-surface-500 flex-shrink-0" />
          </>
        )}
      </button>

      {/* Workspace settings: opens the current workspace's management
          page. Hidden when collapsed (no room) - the top-bar selector
          carries the same gear. The demo workspace stays read-only
          there; its management actions already 403. */}
      {!collapsed && selectedWorkspaceId && (
        <button
          onClick={() => navigate(`/workspaces/${selectedWorkspaceId}`)}
          className="w-9 h-9 flex-shrink-0 flex items-center justify-center rounded-xl bg-surface-900/60 border border-surface-700/30 hover:border-surface-600/60 text-surface-400 hover:text-surface-200 transition-all duration-200"
          title="Workspace settings"
          aria-label="Workspace settings"
        >
          <SettingsIcon size={16} />
        </button>
      )}

      {open && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute left-2 right-2 top-full mt-1 z-20 solid-panel p-1 shadow-xl max-h-60 overflow-y-auto">
            {list.map((ws) => (
              <button
                key={ws.id}
                onClick={() => handleSelect(ws)}
                className={cn(
                  'w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm transition-all duration-150',
                  selectedWorkspaceId === ws.id
                    ? 'bg-primary-500/10 text-primary-400'
                    : 'text-surface-300 hover:bg-surface-800',
                )}
              >
                <span className="flex-1 text-left truncate">{ws.name}</span>
                {ws.is_demo && <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex-shrink-0">demo</span>}
                {selectedWorkspaceId === ws.id && <CheckIcon size={13} className="flex-shrink-0" />}
              </button>
            ))}
            <div className="border-t border-surface-700/50 mt-1 pt-1">
              {/* Guests see demo only: no workspace creation anywhere. */}
              {!isGuest && (
                <button
                  onClick={() => {
                    setOpen(false)
                    // ?new=1 opens the same CreateModal the /workspaces
                    // page uses, instead of landing on the list first.
                    navigate('/workspaces?new=1')
                  }}
                  className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-surface-300 hover:bg-surface-800 transition-all duration-150"
                >
                  <PlusIcon size={14} className="flex-shrink-0" />
                  <span className="flex-1 text-left">New workspace</span>
                </button>
              )}
              <button
                onClick={() => {
                  setOpen(false)
                  navigate('/workspaces')
                }}
                className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-surface-300 hover:bg-surface-800 transition-all duration-150"
              >
                <span className="flex-1 text-left">View all workspaces</span>
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

export default function Sidebar() {
  const { sidebarCollapsed: collapsed, toggleSidebar, mobileSidebarOpen, setMobileSidebarOpen } = useUIStore()
  const clearAuth = useAuthStore((s) => s.clearAuth)
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const clearSelectedWorkspace = useWorkspaceStore((s) => s.clearSelectedWorkspace)
  const queryClient = useQueryClient()
  // Instance brand from setup status (name + tagline from Admin Settings).
  const { data: setupStatus } = useQuery({
    queryKey: ['setup-status'],
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const brand = instanceName(setupStatus)
  const tagline = (setupStatus?.instance_tagline || '').trim()
  const location = useLocation()
  const navigate = useNavigate()
  // Sign-in-only entries stay hidden for guests: a dead click that only
  // bounces to login is worse than a missing entry.
  const isGuest = useIsGuest()
  const visibleSections = NAV_SECTIONS.map((section) => ({
    ...section,
    items: section.items.filter((item) => !item.signedInOnly || !isGuest),
  })).filter((section) => section.items.length > 0)

  // Active-state matching that understands both URL forms of a page:
  // the global route (/agents) and the workspace-scoped twin
  // (/workspaces/:id/agents) that Workspace detail cards link to.
  const isNavItemActive = (itemPath: string, pathname: string) => {
    if (pathname === itemPath) return true
    const scoped = pathname.match(/^\/workspaces\/[^/]+(?:\/(.+))?$/)
    return scoped ? itemPath === `/${scoped[1] || ''}` : false
  }

  const handleSignOut = async () => {
    await serverLogout()
    try { await firebaseSignOut(firebaseAuth) } catch { /* ignore */ }
    clearAuth()
    clearSelectedWorkspace()
    // Drop every cached server response so the next account can't see the
    // previous user's data flash on screen before refetching.
    queryClient.clear()
    localStorage.removeItem('agentos-auth')
    localStorage.removeItem('agentos-workspace')
    navigate('/')
  }

  useEffect(() => {
    setMobileSidebarOpen(false)
  }, [location.pathname, setMobileSidebarOpen])

  useEffect(() => {
    if (mobileSidebarOpen) {
      document.body.style.overflow = 'hidden'
    } else {
      document.body.style.overflow = ''
    }
    return () => { document.body.style.overflow = '' }
  }, [mobileSidebarOpen])

  // Below md the closed sidebar is translated off-canvas but stays in
  // the accessibility tree, so screen readers see every nav link twice
  // (once in the sidebar, once in the visible page). Hide it from the
  // tree while it is off screen; on md and up it is always visible.
  const isMobile = useMediaQuery('(max-width: 767px)')
  const sidebarHidden = isMobile && !mobileSidebarOpen

  return (
    <>
      {mobileSidebarOpen && (
        <div
          className="fixed inset-0 z-30 bg-black/50 backdrop-blur-sm md:hidden"
          onClick={() => setMobileSidebarOpen(false)}
        />
      )}

      <aside
        aria-hidden={sidebarHidden || undefined}
        inert={sidebarHidden || undefined}
        className={cn(
          'fixed left-0 top-0 h-full z-40 flex flex-col',
          'app-sidebar border-r border-surface-700/30',
          // Native-app feel: a spring-like curve instead of linear ease
          'transition-[width,transform] duration-300 ease-[cubic-bezier(0.32,0.72,0,1)]',
          'md:translate-x-0',
          mobileSidebarOpen ? 'translate-x-0' : '-translate-x-full',
          // Width comes from --sidebar-width on the layout root, the
          // same variable the main margin reads. Never hardcode it here.
          'w-[var(--sidebar-width)]',
        )}
      >
        {/* Logo - links home (dashboard for signed-in users, guest
            dashboard for guests; both render on "/"). */}
        <Link
          to="/"
          aria-label="AgentOS Studio - home"
          className={cn('flex items-center h-16 border-b border-white/[0.05] flex-shrink-0', collapsed ? 'justify-center' : 'px-5')}
        >
          <div className="flex items-center gap-3 min-w-0">
            <div className="w-8 h-8 rounded-lg bg-[#111111] border border-surface-700/50 flex items-center justify-center flex-shrink-0">
              <LogoIcon size={17} />
            </div>
            {!collapsed && (
              <div className="min-w-0 leading-tight">
                {brand === 'AgentOS Studio' ? (
                  <>
                    <span className="text-sm font-semibold tracking-tight text-surface-100">
                      Agent<span className="text-primary-400">OS</span>
                    </span>
                    <span className="microlabel block mt-0.5">
                      {tagline || 'studio'}
                    </span>
                  </>
                ) : (
                  <>
                    <span className="text-sm font-semibold tracking-tight text-surface-100 truncate block">
                      {brand}
                    </span>
                    <span className="microlabel block mt-0.5 truncate">
                      {tagline || 'studio'}
                    </span>
                  </>
                )}
              </div>
            )}
          </div>
        </Link>

        {/* Search / Cmd+K */}
        <div className={cn('pt-3 flex-shrink-0', collapsed ? 'px-2' : 'px-3')}>
          {!collapsed && <CommandPaletteTrigger />}
        </div>

        {/* Workspace switcher */}
        <div className={cn('mt-2 flex-shrink-0', collapsed && 'px-2')}>
          <SidebarWorkspaceSwitcher collapsed={collapsed} />
        </div>

        {/* Navigation */}
        <nav className="flex-1 overflow-y-auto py-3 px-2 space-y-4">
          {visibleSections.map((section) => (
            <div key={section.label}>
              {!collapsed && (
                <p className="microlabel px-3 mb-1.5">
                  {section.label}
                </p>
              )}
              <div className="space-y-0.5">
                {section.items.map((item) => {
                  const active = isNavItemActive(item.path, location.pathname)
                  return (
                    <NavLink
                      key={item.path}
                      to={item.path}
                      aria-current={active ? 'page' : undefined}
                      className={cn(
                        'group relative flex items-center gap-3 px-3 py-2 rounded-xl text-[13px] font-medium transition-all duration-200',
                        active
                          ? 'nav-active'
                          : 'text-surface-400 hover:text-surface-100 hover:bg-surface-800/60 active:scale-[0.98]',
                        collapsed && 'justify-center px-2',
                      )}
                    >
                      <>
                        {/* Active accent bar */}
                        {active && !collapsed && (
                          <span className="absolute left-0 top-1/2 -translate-y-1/2 w-0.5 h-5 rounded-full bg-primary-500" />
                        )}
                        <item.icon
                          className="w-[18px] h-[18px] flex-shrink-0 transition-colors"
                          size={18}
                        />
                        {!collapsed && <span className="truncate">{item.label}</span>}
                      </>
                    </NavLink>
                  )
                })}
              </div>
            </div>
          ))}
        </nav>

        {/* Footer */}
        <div className={cn('border-t border-surface-700/30 py-3 flex-shrink-0', collapsed ? 'px-2' : 'px-3')}>
          {/* Local mode: the local user is always signed in, so the guest
              "Sign in to save your work" card and the Sign in / Create
              account buttons never render. There is also nothing to sign
              out of, so the Sign out button is hidden too - Settings stays. */}
          {isAuthenticated || isLocalMode() ? (
            <>
              <button
                onClick={() => navigate('/settings')}
                className={cn(
                  'w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-[13px] font-medium transition-all duration-200 mb-1',
                  'text-surface-400 hover:text-surface-200 hover:bg-surface-800/50',
                  collapsed && 'justify-center px-2',
                )}
              >
                <SettingsIcon size={18} />
                {!collapsed && <span>Settings</span>}
              </button>


              {!isLocalMode() && (
                <button
                  onClick={handleSignOut}
                  className={cn(
                    'w-full flex items-center gap-3 px-3 py-2.5 rounded-xl text-[13px] font-medium transition-all duration-200',
                    'text-surface-400 hover:text-red-400 hover:bg-red-500/10',
                    collapsed && 'justify-center px-2',
                  )}
                >
                  <LogOutIcon size={18} />
                  {!collapsed && <span>Sign out</span>}
                </button>
              )}
            </>
          ) : (
            <div className={cn('space-y-1.5', collapsed && 'flex flex-col items-center')}>
              {!collapsed && (
                <div className="px-3 py-2.5 rounded-xl bg-primary-500/5 border border-primary-500/15">
                  <p className="text-xs font-semibold text-primary-400">Guest mode</p>
                  <p className="text-[11px] text-surface-500 mt-0.5 leading-snug">
                    Explore freely. Sign in to save your work.
                  </p>
                </div>
              )}
              <Link
                to="/login"
                className="btn-primary w-full flex items-center justify-center gap-2 !py-2.5"
              >
                <LogInIcon size={16} />
                {!collapsed && <span>Sign in</span>}
              </Link>
              <Link
                to="/register"
                className="w-full flex items-center justify-center gap-2 px-3 py-2.5 rounded-xl text-[13px] font-medium bg-surface-800/60 hover:bg-surface-800 border border-surface-700/40 text-surface-200 transition-all duration-200"
              >
                <UserPlusIcon size={16} />
                {!collapsed && <span>Create account</span>}
              </Link>
            </div>
          )}

          <button
            onClick={toggleSidebar}
            aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            className="hidden md:flex w-full items-center justify-center gap-2 px-3 py-2 rounded-xl text-surface-500 hover:text-surface-300 hover:bg-surface-800/50 transition-all duration-200 text-[13px] active:scale-[0.97]"
          >
            {collapsed ? <ChevronRightIcon size={16} /> : <><ChevronLeftIcon size={16} /> Collapse</>}
          </button>
          <button
            onClick={() => setMobileSidebarOpen(false)}
            className="flex md:hidden w-full items-center justify-center gap-2 px-3 py-2 rounded-xl text-surface-500 hover:text-surface-300 hover:bg-surface-800/50 transition-all duration-200 text-[13px]"
          >
            <XIcon size={16} /> Close
          </button>
        </div>
      </aside>
    </>
  )
}
