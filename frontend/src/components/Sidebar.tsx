import { Link, NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useEffect, useRef, useState } from 'react'
import { cn } from '@/utils/cn'
import { ActivityIcon, ArchiveIcon, BarChart3Icon, BotIcon, ClipboardCheckIcon, BrainIcon, CompassIcon, LayersIcon, LockIcon, MessageSquareIcon, RouteIcon, ShieldCheckIcon, UserCogIcon, ChevronLeftIcon, ChevronRightIcon, CpuIcon, DashboardIcon, GaugeIcon, GlobeIcon, InfoIcon, KeyIcon, LinkIcon, LogInIcon, LogoIcon, LogOutIcon, NetworkIcon, PlayIcon, PlusIcon, SearchIcon, ServerIcon, ScrollTextIcon, SettingsIcon, TrashIcon, TrendingUpIcon, UserPlusIcon, UsersIcon, WorkflowIcon, WrenchIcon, XIcon, CheckIcon, ChevronDownIcon, WalletIcon, WebhookIcon } from '@/components/Icons'
import type { IconProps } from '@/components/Icons'
import { useAuthStore } from '@/stores/authStore'
import { useUIStore } from '@/stores/uiStore'
import { isLocalMode } from '@/utils/localMode'
import { firebaseAuth, firebaseSignOut } from '@/services/firebase'
import { CommandPaletteTrigger, useCommandPalette } from '@/components/CommandPalette'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import api, { serverLogout } from '@/services/api'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useSelectedWorkspace, useWorkspaceListState } from '@/api/workspaces'
import { useIsGuest } from '@/utils/guest'
import { fetchSetupStatus } from '@/services/demo'
import { instanceName } from '@/utils/setupFlags'
import { keys } from '@/api/keys'
import { preloadPage } from '@/utils/preloadPage'
import { nextNavScrollTop } from '@/utils/navScroll'
import GithubLink from '@/components/GithubLink'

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

const NAV_SECTIONS: { label: string; items: { label: string; path: string; icon: React.FC<IconProps>; signedInOnly?: boolean; advanced?: boolean; superuserOnly?: boolean }[] }[] = [
  {
    label: 'Overview',
    items: [
      { label: 'Dashboard', path: '/dashboard', icon: DashboardIcon },
      { label: 'Approvals', path: '/approvals', icon: ShieldCheckIcon, signedInOnly: true },
      { label: 'Invites', path: '/invites', icon: UserPlusIcon },
      // People and roles for the selected workspace, right under
      // Invites: member management used to be buried at the bottom
      // of the workspace page where nobody found Remove.
      { label: 'Members', path: '/members', icon: UserCogIcon, signedInOnly: true },
      { label: 'Gallery', path: '/gallery', icon: CompassIcon },
    ],
  },
  {
    label: 'Build',
    items: [
      { label: 'Agents', path: '/agents', icon: BotIcon },
      { label: 'Agent Teams', path: '/teams', icon: UsersIcon },
      { label: 'Orchestrators', path: '/orchestrators', icon: NetworkIcon },
      { label: 'Workflows', path: '/workflows', icon: WorkflowIcon },
      { label: 'Prompts', path: '/prompts', icon: MessageSquareIcon },
      { label: 'Tools', path: '/tools', icon: WrenchIcon },
      { label: 'MCP', path: '/mcp', icon: CpuIcon },
      { label: 'Connectors', path: '/connectors', icon: LinkIcon },
    ],
  },
  {
    label: 'Data',
    items: [
      { label: 'Memory', path: '/memory', icon: BrainIcon },
      { label: 'Knowledge', path: '/knowledge', icon: LayersIcon },
      { label: 'Artifacts', path: '/artifacts', icon: ArchiveIcon },
      { label: 'Trash', path: '/trash', icon: TrashIcon, signedInOnly: true },
      { label: 'Graphs', path: '/graphs', icon: RouteIcon, advanced: true },
      { label: 'Telemetry', path: '/telemetry', icon: ActivityIcon },
      { label: 'Logs', path: '/logs', icon: ScrollTextIcon },
    ],
  },
  {
    label: 'Test & Ship',
    items: [
      { label: 'Playground', path: '/playground', icon: PlayIcon },
      // Sign-in-only pages: guests would only bounce to login after the
      // click, so the entries stay hidden for them instead.
      { label: 'Evaluations', path: '/evaluations', icon: BarChart3Icon, signedInOnly: true },
      { label: 'Review Queue', path: '/quality', icon: ClipboardCheckIcon, signedInOnly: true },
      { label: 'A/B Testing', path: '/ab-testing', icon: TrendingUpIcon, signedInOnly: true, advanced: true },
      { label: 'Infrastructure', path: '/iac', icon: ServerIcon, signedInOnly: true, advanced: true },
      { label: 'Webhook Debugger', path: '/webhook-debugger', icon: WebhookIcon, signedInOnly: true, advanced: true },
      { label: 'Budget', path: '/budget', icon: WalletIcon, signedInOnly: true },
    ],
  },
  {
    // Profile and API Keys moved into the one Settings page (tabs);
    // Admin has its own sidebar entry below. Providers and Secrets
    // stay here: they are their own surfaces, not settings sections.
    // Keys & Secrets is the map that says which kind goes where.
    label: 'Access',
    items: [
      { label: 'Keys & Secrets', path: '/keys', icon: KeyIcon, signedInOnly: true },
      { label: 'Providers', path: '/providers', icon: GlobeIcon, signedInOnly: true },
      { label: 'Secrets', path: '/secrets', icon: LockIcon, signedInOnly: true },
    ],
  },
  {
    // Deployment config is not user settings: it lives on its own
    // page, and only superusers ever see the entry.
    label: 'Admin',
    items: [
      { label: 'Admin', path: '/admin', icon: GaugeIcon, signedInOnly: true, superuserOnly: true },
    ],
  },
]

// Workspace switcher embedded in the sidebar (collapsed → chevron only)
function SidebarWorkspaceSwitcher({ collapsed }: { collapsed: boolean }) {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const { id: selectedWorkspaceId, name: selectedWorkspaceName } = useSelectedWorkspace()
  const { setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()
  // One list for every switcher: the user's own workspaces, plus the
  // public demo workspace merged in for guests only. The name above is
  // derived from the same list, not stored (T23 F3).
  const { list, isLoading, isError, refetch } = useWorkspaceListState()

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

  // A failed or still-loading workspace list used to hide this whole
  // switcher (list.length === 0 returned null), so a backend outage
  // took the "Personal" switcher and its initial tile out of the
  // sidebar with it. The switcher stays now: with no list it shows
  // the last-known workspace name from the store and its dropdown
  // stays shut, instead of vanishing.
  const listEmpty = list.length === 0
  // With no selection at all the switcher still renders: a loading
  // state while the list is in flight, a retry state once it has
  // failed. Returning null here used to drop the switcher out of the
  // sidebar entirely on a fresh sign-in, so the header had no
  // workspace control at all.
  if (listEmpty && !selectedWorkspaceId) {
    return (
      <div className={cn('relative px-2', !collapsed && 'flex items-center gap-1')}>
        <button
          onClick={() => { if (isError) refetch() }}
          disabled={!isError}
          className={cn(
            'flex items-center gap-2.5 px-3 h-9 rounded-xl text-sm transition-all duration-200',
            'bg-surface-900/60 border border-surface-700/30 hover:border-surface-600/60 text-surface-200',
            collapsed ? 'w-full justify-center px-1' : 'flex-1 min-w-0',
          )}
          title={isLoading ? 'Loading workspaces…' : isError ? 'Workspace list failed to load - click to retry' : 'You have no workspaces yet'}
        >
          <span className={cn(
            'flex items-center justify-center w-5 h-5 rounded-md text-[10px] font-bold flex-shrink-0',
            'bg-primary-500/15 text-primary-400 border border-primary-500/25',
          )}>
            {isLoading ? '…' : isError ? '!' : 'W'}
          </span>
          {!collapsed && (
            <span className="flex-1 text-left truncate text-[13px]">
              {isLoading ? 'Loading workspaces…' : isError ? 'Workspaces unavailable - retry' : 'No workspaces yet'}
            </span>
          )}
        </button>
      </div>
    )
  }

  // Switching workspace stays on the same page: every page reads the
  // selected workspace from the store and refetches under it, so
  // navigating away just loses the user's place. Only a
  // workspace-scoped URL carries the old workspace id, so only that
  // needs rewriting to the new one.
  const handleSelect = (ws: { id: string; name: string }) => {
    setSelectedWorkspace(ws.id, isGuest ? 'guest' : 'signed-in', ws.name)
    setOpen(false)
    const scoped = location.pathname.match(/^\/workspaces\/[^/]+(\/.*)?$/)
    if (scoped) {
      navigate(`/workspaces/${ws.id}${scoped[1] ?? ''}`)
    }
  }

  return (
    <div className={cn('relative px-2', !collapsed && 'flex items-center gap-1')}>
      <button
        onClick={() => setOpen(!open)}
        disabled={listEmpty}
        className={cn(
          'flex items-center gap-2.5 px-3 h-9 rounded-xl text-sm transition-all duration-200',
          'bg-surface-900/60 border border-surface-700/30 hover:border-surface-600/60 text-surface-200',
          collapsed ? 'w-full justify-center px-1' : 'flex-1 min-w-0',
        )}
        title={listEmpty ? 'Workspace list unavailable right now' : selectedWorkspaceName || 'Select workspace'}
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

      {/* Workspace members & details: opens the current workspace's
          management page (members, invites, rename). Hidden when
          collapsed (no room) - the top-bar selector carries the same
          gear. The demo workspace stays read-only there; its
          management actions already 403. */}
      {!collapsed && selectedWorkspaceId && !isGuest && (
        <button
          onClick={() => navigate(`/workspaces/${selectedWorkspaceId}`)}
          className="w-9 h-9 flex-shrink-0 flex items-center justify-center rounded-xl bg-surface-900/60 border border-surface-700/30 hover:border-surface-600/60 text-surface-400 hover:text-surface-200 transition-all duration-200"
          title="Workspace members & details"
          aria-label="Workspace members & details"
        >
          <SettingsIcon size={16} />
        </button>
      )}

      {open && !listEmpty && (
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

// Last nav scroll position, kept across remounts so navigating (or a
// remount on layout switch) never resets the sidebar to the top (#519).
let savedNavScrollTop = 0

export default function Sidebar() {
  const { sidebarCollapsed: collapsed, toggleSidebar, mobileSidebarOpen, setMobileSidebarOpen } = useUIStore()
  const openPalette = useCommandPalette((s) => s.open)
  const clearAuth = useAuthStore((s) => s.clearAuth)
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const user = useAuthStore((s) => s.user)
  const clearSelectedWorkspace = useWorkspaceStore((s) => s.clearSelectedWorkspace)
  const queryClient = useQueryClient()
  // Instance brand from setup status (name + tagline from Admin Settings).
  const { data: setupStatus } = useQuery({
    queryKey: keys.setupStatus,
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
    items: section.items.filter(
      (item) => (!item.signedInOnly || !isGuest) && (!item.superuserOnly || user?.isSuperuser),
    ),
  })).filter((section) => section.items.length > 0)

  // Advanced pages (Evaluations, A/B Testing, Infrastructure, Webhook
  // Debugger, Graphs) hide under one "More" group until the workspace
  // has its first agent: five expert pages on day one is noise. The
  // agents list shares its query key with the Agents page, so this is
  // a cache hit once that page has loaded.
  const { id: selectedWorkspaceId } = useSelectedWorkspace()
  const { data: agentsData } = useQuery({
    queryKey: keys.agents(selectedWorkspaceId),
    queryFn: () => api.get(`/workspaces/${selectedWorkspaceId}/agents/`).then((r) => r.data),
    enabled: !!selectedWorkspaceId,
  })
  const hasAgents = Array.isArray(agentsData) && agentsData.length > 0
  // Approvals badge (#426): same inbox query the Approvals page uses,
  // so deciding there updates the count here. One cheap fetch a
  // minute at most, never for guests, and a viewer workspace 403s
  // quietly into no badge instead of retrying.
  const { data: approvalsData } = useQuery({
    queryKey: keys.approvalsInbox(selectedWorkspaceId),
    queryFn: () =>
      api.get<{ total: number }>(`/workspaces/${selectedWorkspaceId}/approvals`).then((r) => r.data),
    enabled: !!selectedWorkspaceId && !isGuest,
    staleTime: 60_000,
    refetchInterval: 60_000,
    retry: false,
  })
  const approvalsPending = approvalsData?.total || 0
  const [moreOpen, setMoreOpen] = useState(false)
  const shownSections = visibleSections.map((section) => ({
    ...section,
    items: section.items.filter((item) => hasAgents || !item.advanced),
  })).filter((section) => section.items.length > 0)
  const moreItems = hasAgents
    ? []
    : visibleSections.flatMap((section) => section.items.filter((item) => item.advanced))

  // Active-state matching that understands both URL forms of a page:
  // the global route (/agents) and the workspace-scoped twin
  // (/workspaces/:id/agents) that Workspace detail cards link to.
  // A detail page counts as its section too (/agents/:id is still
  // Agents), so opening a record never leaves the sidebar blank or
  // lights up a neighbour entry. Workflow pages have no sidebar entry
  // by design, so they highlight nothing.
  const isNavItemActive = (itemPath: string, pathname: string) => {
    // The dashboard lives at both / and /dashboard (the logo links
    // home to /): / lights up Dashboard and nothing else, so coming
    // home never leaves the previous page highlighted.
    if (itemPath === '/dashboard' && pathname === '/') return true
    // Segment-boundary prefix match: /agents matches /agents/:id but
    // never /agents-foo.
    const under = (path: string) => path === itemPath || path.startsWith(`${itemPath}/`)
    const scoped = pathname.match(/^\/workspaces\/[^/]+(?:\/(.+))?$/)
    if (scoped) {
      // One highlight only: /workspaces/:id/agents lights Agents, not
      // Workspaces too. The workspace root itself lights Workspaces.
      if (!scoped[1]) return itemPath === '/workspaces'
      return under(`/${scoped[1]}`)
    }
    return under(pathname)
  }

  // Nav intent warms both halves of the next page: its chunk now,
  // its main list data via a dynamically imported prefetcher (keeps
  // the GraphQL fetchers out of the eager bundle). The click then
  // lands on content instead of a skeleton. Best effort only.
  const warmNavItem = (path: string) => {
    void preloadPage(path)
    void import('@/utils/prefetchPageData')
      .then((m) => m.prefetchPageData(queryClient, path, selectedWorkspaceId, isGuest))
      .catch(() => {})
  }

  const renderNavItem = (item: { label: string; path: string; icon: React.FC<IconProps> }) => {
    const active = isNavItemActive(item.path, location.pathname)
    return (
      <NavLink
        key={item.path}
        to={item.path}
        onMouseEnter={() => warmNavItem(item.path)}
        onFocus={() => warmNavItem(item.path)}
        onTouchStart={() => warmNavItem(item.path)}
        aria-current={active ? 'page' : undefined}
        aria-label={item.label}
        title={item.label}
        className={cn(
          // Fixed row height: expanded rows measure the 13px label
          // (~19.5px line) and collapsed rows only the 18px icon, so
          // without h-9 every row is ~1.5px shorter collapsed and the
          // whole stack drifts up on collapse. Icon-only links also
          // get a name + hover tooltip, so aiming at one icon can
          // never silently land on its neighbour.
          // No colour transition (#467): the 200ms fade left the previous
          // page black-highlighted and the current page grey mid-
          // navigation, labels grey-on-grey. Active swaps instantly;
          // only the press scale animates.
          'group relative flex items-center gap-3 px-3 py-2 h-9 rounded-xl text-[13px] font-medium transition-transform duration-200',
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
            className="w-[18px] h-[18px] flex-shrink-0"
            size={18}
          />
          {!collapsed && <span className="truncate">{item.label}</span>}
          {item.path === '/approvals' && approvalsPending > 0 && (
            <span
              data-testid="approvals-badge"
              className={cn(
                'flex items-center justify-center min-w-5 h-5 px-1 rounded-full text-[11px] font-bold flex-shrink-0',
                'bg-amber-500/15 text-amber-400 border border-amber-500/30',
                collapsed ? 'absolute -top-1 -right-1' : 'ml-auto',
              )}
            >
              {approvalsPending}
            </span>
          )}
        </>
      </NavLink>
    )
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

  // Bug 17: in a short window the entries below the fold are only
  // reachable by scrolling the sidebar, and the active entry can sit
  // below the fold unseen. Bring it into view on every navigation so
  // the current page is always visible without a manual scroll.
  // #437: scroll ONLY the nav container, by hand. scrollIntoView
  // scrolls every scrollable ancestor: it matched the footer
  // Settings button (also .nav-active) and yanked the whole aside,
  // hiding the top entries and overlapping the footer over nav
  // labels, and the offset survived reloads. The header and footer
  // are fixed flex rows; the nav between them is the one scroller.
  const navRef = useRef<HTMLElement | null>(null)
  // More-below fade (#549): the clipped next row at the fold read
  // as covered by the pinned footer, with no cue it scrolls. A
  // gradient at the nav's bottom edge says "more below" without
  // covering a label the way the old pill did (#526).
  const [navMoreBelow, setNavMoreBelow] = useState(false)
  useEffect(() => {
    const nav = navRef.current
    if (nav && savedNavScrollTop > 0) nav.scrollTop = savedNavScrollTop
    // Mount only: route changes keep the live scrollTop (the nav is
    // not remounted per route), the effect below only nudges it when
    // the active entry is out of view.
  }, [])
  useEffect(() => {
    const nav = navRef.current
    const el = nav?.querySelector('.nav-active')
    if (!nav || !el) return
    // #526: preserve the scroll position across navigation. Only a
    // fully off-screen active entry moves the nav, by the minimum
    // amount. A partially visible entry counts as on-screen:
    // nudging for it made the sidebar jump between pages depending
    // on where the clicked row sat at the fold.
    nav.scrollTop = nextNavScrollTop(
      nav.scrollTop,
      nav.getBoundingClientRect(),
      el.getBoundingClientRect(),
    )
    savedNavScrollTop = nav.scrollTop
  }, [location.pathname])

  // Keep the saved position current as the user scrolls, so a
  // remount restores where they left the nav (#519). No "More
  // below" pill (#526): even in a reserved slot below the nav it
  // sat flush against the half-clipped bottom label mid-scroll and
  // read as covering it. The always-visible thin scrollbar with a
  // reserved gutter is the scroll cue now, and it can never cover
  // a label.
  useEffect(() => {
    const nav = navRef.current
    if (!nav) return
    const update = () => {
      savedNavScrollTop = nav.scrollTop
      setNavMoreBelow(nav.scrollHeight - nav.scrollTop - nav.clientHeight > 4)
    }
    update()
    nav.addEventListener('scroll', update, { passive: true })
    window.addEventListener('resize', update)
    return () => {
      nav.removeEventListener('scroll', update)
      window.removeEventListener('resize', update)
    }
  }, [location.pathname])

  useEffect(() => {
    if (!mobileSidebarOpen) return
    // Save and restore the exact prior values: writing '' on close
    // used to release an open overlay's scroll lock (useOverlay).
    const prevBody = document.body.style.overflow
    const prevRoot = document.documentElement.style.overflow
    document.body.style.overflow = 'hidden'
    document.documentElement.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = prevBody
      document.documentElement.style.overflow = prevRoot
    }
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
          'fixed left-0 top-0 h-full max-h-dvh z-40 flex flex-col overflow-hidden',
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
        <div className={cn('flex items-center h-16 border-b border-white/[0.05] flex-shrink-0 gap-2', collapsed ? 'justify-center px-1' : 'px-4')}>
        <Link
          to="/"
          className="flex items-center min-w-0 flex-1"
        >
          <div className="flex items-center gap-3 min-w-0">
            <LogoIcon size={42} />
            <span className="sr-only">AgentOS studio</span>
            {!collapsed && (
              <div className="min-w-0 leading-tight">
                {brand === 'AgentOS' || brand === 'AgentOS Studio' ? (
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
        {!collapsed && <GithubLink />}
        </div>

        {/* Search / Cmd+K - fixed height (12px top padding + 38px
            trigger) in both states: the trigger unmounts when
            collapsed, and without the fixed height the whole nav
            below it jumped up ~38px on every collapse. */}
        <div className={cn('pt-3 flex-shrink-0 h-[50px]', collapsed ? 'px-2' : 'px-3')}>
          {collapsed ? (
            <button onClick={openPalette} aria-label="Search" title="Search (Ctrl+K)" className="w-full h-[38px] flex items-center justify-center rounded-xl text-surface-400 hover:text-surface-200 hover:bg-surface-800/60 border border-surface-700/20 bg-surface-900/40 transition-colors">
              <SearchIcon size={16} />
            </button>
          ) : <CommandPaletteTrigger />}
        </div>

        {/* Workspace switcher */}
        <div className={cn('mt-2 flex-shrink-0', collapsed && 'px-2')}>
          <SidebarWorkspaceSwitcher collapsed={collapsed} />
        </div>

        {/* Navigation */}
        <div className="relative flex-1 min-h-0 flex flex-col">
        {/* overflow-anchor none (#526): nav content height changes
            as queries resolve (advanced entries move out of More,
            the approvals badge appears), and browser scroll
            anchoring answered by shifting scrollTop, so the nav
            jumped between pages. Position is ours to keep. */}
        <nav ref={navRef} aria-label="Main" data-testid="sidebar-nav" className="sidebar-nav flex-1 min-h-0 min-w-0 overflow-y-auto overflow-x-hidden overscroll-contain py-3 px-2 pb-10 space-y-4 [scroll-padding-bottom:2.5rem] [scrollbar-gutter:stable] [overflow-anchor:none] [scrollbar-width:thin]">
          {shownSections.map((section) => (
            <div key={section.label}>
              {/* Label stays in the DOM when collapsed, just
                  invisible: unmounting it dropped ~22px per section,
                  so every nav item below shifted up on collapse and
                  clicks landed on the wrong row. */}
              <p className={cn('microlabel px-3 mb-1.5', collapsed && 'invisible')}>
                {section.label}
              </p>
              <div className="space-y-0.5">
                {section.items.map((item) => renderNavItem(item))}
              </div>
            </div>
          ))}
          {moreItems.length > 0 && (
            <div>
              <p className={cn('microlabel px-3 mb-1.5', collapsed && 'invisible')}>
                More
              </p>
              <div className="space-y-0.5">
                <button
                  onClick={() => setMoreOpen(!moreOpen)}
                  aria-expanded={moreOpen}
                  aria-label="More"
                  title="More"
                  className={cn(
                    'w-full flex items-center gap-3 px-3 py-2 h-9 rounded-xl text-[13px] font-medium transition-all duration-200',
                    'text-surface-400 hover:text-surface-100 hover:bg-surface-800/60 active:scale-[0.98]',
                    collapsed && 'justify-center px-2',
                  )}
                >
                  <ChevronDownIcon
                    size={18}
                    className={cn('w-[18px] h-[18px] flex-shrink-0 transition-transform', moreOpen && 'rotate-180')}
                  />
                  {!collapsed && <span className="truncate">More</span>}
                </button>
                {moreOpen && moreItems.map((item) => renderNavItem(item))}
              </div>
            </div>
          )}
        </nav>
        {navMoreBelow && (
          <div
            aria-hidden="true"
            data-testid="sidebar-nav-more-below"
            className="pointer-events-none absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t from-[var(--sidebar-bg)] to-transparent"
          />
        )}
        </div>

        {/* Footer: a plain flex row after the scrolling nav, never
            positioned over it (#534). It caps its own height and
            scrolls internally on short windows so it can never
            squeeze the nav to nothing or interleave with it. */}
        <div data-testid="sidebar-footer" className={cn('border-t border-surface-700/30 py-3 flex-shrink-0 max-h-[45dvh] overflow-y-auto', collapsed ? 'px-2' : 'px-3')}>
          {/* Local mode: the local user is always signed in, so the guest
              "Sign in to save your work" card and the Sign in / Create
              account buttons never render. There is also nothing to sign
              out of, so the Sign out button is hidden too - Settings stays. */}
          {isAuthenticated || isLocalMode() ? (
            <>
              <button
                onClick={() => navigate('/settings')}
                aria-label="Settings"
                title="Settings"
                aria-current={location.pathname.startsWith('/settings') ? 'page' : undefined}
                className={cn(
                  'w-full flex items-center gap-3 px-3 py-2 rounded-xl text-[13px] font-medium transition-transform duration-200 mb-1',
                  location.pathname.startsWith('/settings')
                    ? 'nav-active'
                    : 'text-surface-400 hover:text-surface-200 hover:bg-surface-800/50',
                  collapsed && 'justify-center px-2',
                )}
              >
                <SettingsIcon size={18} />
                {!collapsed && <span>Settings</span>}
              </button>


              {!isLocalMode() && (
                <button
                  onClick={handleSignOut}
                  aria-label="Sign out"
                  title="Sign out"
                  className={cn(
                    'w-full flex items-center gap-3 px-3 py-2 rounded-xl text-[13px] font-medium transition-all duration-200',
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
              {/* Hide on short windows, not narrow ones (#534):
                  max-[700px] is a width query, so the guest box
                  stayed and ate nav height exactly when height
                  was scarce, covering the lower sections. */}
              {!collapsed && (
                <div data-testid="sidebar-guest-box" className="px-3 py-2.5 rounded-xl bg-primary-500/5 border border-primary-500/15 [@media(max-height:700px)]:hidden">
                  <p className="text-xs font-semibold text-primary-400">Guest mode</p>
                  <p className="text-[11px] text-surface-500 mt-0.5 leading-snug">
                    Explore freely. Sign in to save your work.
                  </p>
                </div>
              )}
              <Link
                to="/login"
                className="btn-primary w-full h-9 px-3 text-[13px] flex items-center justify-center gap-2"
              >
                <LogInIcon size={16} />
                {!collapsed && <span>Sign in</span>}
              </Link>
            </div>
          )}

          <button
            onClick={() => navigate('/help', { state: { from: location.pathname } })}
            aria-label="Help and bug report"
            title="Help and bug report"
            aria-current={location.pathname.startsWith('/help') ? 'page' : undefined}
            className={cn(
              'w-full flex items-center gap-3 px-3 py-2 rounded-xl text-[13px] font-medium transition-transform duration-200 mb-1',
              location.pathname.startsWith('/help')
                ? 'nav-active'
                : 'text-surface-400 hover:text-surface-200 hover:bg-surface-800/50',
              collapsed && 'justify-center px-2',
            )}
          >
            <InfoIcon size={18} />
            {!collapsed && <span>Help</span>}
          </button>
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

