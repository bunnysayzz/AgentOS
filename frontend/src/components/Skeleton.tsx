import type { ReactNode } from 'react'
import { cn } from '@/utils/cn'

interface SkeletonProps {
  className?: string
}

export function Skeleton({ className }: SkeletonProps) {
  return (
    <div
      className={cn(
        'animate-pulse motion-reduce:animate-none rounded-lg bg-surface-800/50',
        className,
      )}
    />
  )
}

export function SkeletonCard() {
  return (
    <div className="card p-5 space-y-3 min-w-0 overflow-hidden">
      <Skeleton className="h-4 w-3/4" />
      <Skeleton className="h-3 w-1/2" />
      <Skeleton className="h-3 w-full" />
      <div className="flex gap-2 pt-2">
        <Skeleton className="h-6 w-16 rounded-full" />
        <Skeleton className="h-6 w-20 rounded-full" />
      </div>
    </div>
  )
}

export function SkeletonTable({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2 min-w-0 overflow-hidden">
      {/* Header */}
      <div className="flex gap-4 px-4 py-3 min-w-0">
        <Skeleton className="h-4 w-1/4" />
        <Skeleton className="h-4 w-1/4" />
        <Skeleton className="h-4 w-1/4" />
        <Skeleton className="h-4 w-1/6" />
      </div>
      {/* Rows */}
      {Array.from({ length: rows }).map((_, i) => (
        <div key={i} className="flex gap-4 px-4 py-4 border-t border-surface-800/50 min-w-0">
          <Skeleton className="h-4 w-1/4" />
          <Skeleton className="h-4 w-1/4" />
          <Skeleton className="h-4 w-1/4" />
          <Skeleton className="h-4 w-1/6" />
        </div>
      ))}
    </div>
  )
}

export function SkeletonStatCard() {
  return (
    <div className="card p-5 space-y-3 min-w-0 overflow-hidden">
      <Skeleton className="h-[18px] w-[18px] rounded" />
      <Skeleton className="h-8 w-16" />
      <Skeleton className="h-3 w-20" />
    </div>
  )
}

export function SkeletonPage() {
  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-hidden">
      {/* Page header */}
      <div className="flex items-center justify-between gap-3 min-w-0">
        <div className="space-y-2">
          <Skeleton className="h-8 w-40 max-w-[60vw]" />
          <Skeleton className="h-4 w-64 max-w-[75vw]" />
        </div>
        <Skeleton className="h-9 w-28 max-w-[30vw] shrink-0 rounded-xl" />
      </div>

      {/* Stats cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {Array.from({ length: 4 }).map((_, i) => (
          <SkeletonCard key={i} />
        ))}
      </div>

      {/* Content area */}
      <div className="glass-panel p-5 min-w-0 overflow-hidden">
        <SkeletonTable rows={4} />
      </div>
    </div>
  )
}

function SkeletonHeader() {
  return (
    <div className="flex items-center justify-between gap-3 min-w-0">
      <div className="space-y-2">
        <Skeleton className="h-7 w-40 max-w-[60vw]" />
        <Skeleton className="h-4 w-64 max-w-[75vw]" />
      </div>
      <Skeleton className="h-9 w-28 max-w-[30vw] shrink-0 rounded-xl" />
    </div>
  )
}

// Telemetry stats tab: six stat cards in the same 2/3/6 grid as the
// loaded page, then the events-by-type panel.
export function SkeletonTelemetry() {
  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-hidden">
      <SkeletonHeader />
      <div className="flex gap-2 overflow-hidden">
        {Array.from({ length: 5 }).map((_, i) => (
          <Skeleton key={i} className="h-9 w-24 rounded-full" />
        ))}
      </div>
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
        {Array.from({ length: 6 }).map((_, i) => (
          <SkeletonStatCard key={i} />
        ))}
      </div>
      <div className="glass-panel p-5 space-y-3">
        <Skeleton className="h-5 w-32" />
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="flex items-center justify-between py-1.5">
            <Skeleton className="h-4 w-24" />
            <Skeleton className="h-2 w-24 rounded-full" />
          </div>
        ))}
      </div>
    </div>
  )
}

// Execution Graphs: recent-executions list panel, the load-by-ID row,
// then the tall graph canvas.
export function SkeletonGraphs() {
  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-hidden">
      <SkeletonHeader />
      <div className="glass-panel p-5 space-y-3">
        <Skeleton className="h-4 w-36" />
        {Array.from({ length: 4 }).map((_, i) => (
          <div key={i} className="flex items-center gap-3 py-2.5 border-t border-surface-800/50">
            <Skeleton className="h-5 w-16 rounded-full" />
            <Skeleton className="h-4 w-1/3" />
            <Skeleton className="h-4 w-20 ml-auto" />
          </div>
        ))}
      </div>
      <div className="flex gap-2">
        <Skeleton className="h-9 flex-1 rounded-xl" />
        <Skeleton className="h-9 w-28 rounded-xl" />
      </div>
      <div className="glass-panel p-5 min-w-0 overflow-hidden">
        <Skeleton className="h-96 w-full" />
      </div>
    </div>
  )
}

// Orchestrators: a two-column grid of cards.
export function SkeletonCardGrid({ cards = 2 }: { cards?: number }) {
  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-hidden">
      <SkeletonHeader />
      <div className="grid gap-4 md:grid-cols-2">
        {Array.from({ length: cards }).map((_, i) => (
          <SkeletonCard key={i} />
        ))}
      </div>
    </div>
  )
}

// Artifacts: filter chips, then a list of cards.
export function SkeletonList({ rows = 3 }: { rows?: number }) {
  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-hidden">
      <SkeletonHeader />
      <div className="flex gap-2 items-center">
        {Array.from({ length: 4 }).map((_, i) => (
          <Skeleton key={i} className="h-7 w-16 rounded-full" />
        ))}
      </div>
      <div className="grid gap-3">
        {Array.from({ length: rows }).map((_, i) => (
          <SkeletonCard key={i} />
        ))}
      </div>
    </div>
  )
}

// Route-aware Suspense fallback: the generic SkeletonPage (four stat
// cards + table) only matches pages shaped like that. The pages below
// never look like it, so they get a skeleton shaped like their own
// final layout instead of flashing the wrong shape on every navigation.
// The fallback also names the page being loaded: a navigation that
// only shows grey bars reads as the old page stuck, not as a page on
// its way in.
/** The one route-title map. Layout uses it for document.title and
    the skeleton below uses it for its loading label, so the two can
    never drift apart again (Logs, Admin and the dashboard root used
    to fall back to a generic title in one of them). Pages do not set
    their own document.title. */
export const ROUTE_TITLES: Record<string, string> = {
  dashboard: 'Dashboard', workspaces: 'Workspaces', agents: 'Agents',
  gallery: 'Gallery', workflows: 'Workflows', tools: 'Tools',
  prompts: 'Prompts', secrets: 'Secrets', artifacts: 'Artifacts',
  memory: 'Memory', knowledge: 'Knowledge', telemetry: 'Telemetry',
  graphs: 'Execution Graphs', logs: 'Logs', approvals: 'Approvals',
  keys: 'Keys & Secrets', connectors: 'Connectors',
  mcp: 'MCP', providers: 'Providers', 'api-keys': 'API Keys',
  playground: 'Playground', budget: 'Budget', 'webhook-debugger': 'Webhook Debugger',
  evaluations: 'Evaluations', quality: 'Review Queue', 'ab-testing': 'A/B Testing', iac: 'Infrastructure',
  profile: 'Profile', teams: 'Agent Teams', orchestrators: 'Orchestrators',
  settings: 'Settings', admin: 'Admin',
  invites: 'Invites', members: 'Members', invite: 'Accept invite', setup: 'Setup',
  privacy: 'Privacy', terms: 'Terms', trash: 'Trash', help: 'Help',
  login: 'Sign in', register: 'Create account',
  'forgot-password': 'Reset password', 'verify-email': 'Verify email', 'reset-password': 'Set a new password',
}

/** Title label for a pathname, or '' when no segment names a page.
    The root is the dashboard. The last matching segment wins, so
    /workspaces/:id/logs is Logs, not Workspaces. */
export function routeTitleLabel(pathname: string): string {
  const segments = pathname.split('/').filter(Boolean)
  if (segments.length === 0) return 'Dashboard'
  let label = ''
  for (const seg of segments) if (ROUTE_TITLES[seg]) label = ROUTE_TITLES[seg]
  return label
}

function skeletonTitle(pathname: string): string {
  return routeTitleLabel(pathname) || 'Page'
}

export function RouteSkeleton({ pathname }: { pathname: string }) {
  let skeleton: ReactNode
  if (/(^|\/)telemetry$/.test(pathname)) skeleton = <SkeletonTelemetry />
  else if (/(^|\/)graphs$/.test(pathname)) skeleton = <SkeletonGraphs />
  else if (/(^|\/)orchestrators$/.test(pathname)) skeleton = <SkeletonCardGrid />
  else if (/(^|\/)artifacts$/.test(pathname)) skeleton = <SkeletonList />
  else skeleton = <SkeletonPage />
  return (
    <div aria-busy="true" aria-live="polite">
      <p className="text-sm text-surface-500 mb-6">{`Loading ${skeletonTitle(pathname)}…`}</p>
      {skeleton}
    </div>
  )
}
