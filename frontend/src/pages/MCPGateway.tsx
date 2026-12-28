import { useState } from 'react'
import { Link, Navigate, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowRightIcon, CompassIcon, CopyIcon, CpuIcon, DatabaseIcon, GlobeIcon, MessageSquareIcon, PlusIcon, ServerIcon, WrenchIcon, ZapIcon,
} from '@/components/Icons'
import { useIsGuest } from '@/utils/guest'
import api from '@/services/api'
import CustomMcpServers, { type MarketplacePrefill } from '@/components/mcp/CustomMcpServers'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaces } from '@/api/workspaces'
import PageHeader from '@/components/PageHeader'
import { Skeleton } from '@/components/Skeleton'
import EmptyState from '@/components/EmptyState'
import TabBar, { type TabItem } from '@/components/TabBar'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'

interface MarketplaceServer {
  id: string; name: string; description: string; command: string;
  args: string[]; env_vars: string[]; homepage: string; category: string;
  url: string | null; transport: string; auth_type: string; tools: string[];
}

type TabId = 'servers'

// One direction only. "Your servers" is what MCP means here: external
// MCP servers the user connects to, so their tools reach agents in
// this workspace. The other direction, external clients connecting TO
// AgentOS, lives in Settings > API Keys, where external access already
// lives (the key for it comes from there too).
const TABS: TabItem<TabId>[] = [
  { id: 'servers', label: 'Your servers', icon: DatabaseIcon },
]

// Old tabs moved out: chat lives in the Playground, models on the
// Providers page, calls and costs on Telemetry, and the AgentOS server
// instructions in Settings > API Keys. Old deep links redirect to the
// new home instead of landing on a blank page.
const MOVED_TABS: Record<string, string> = {
  chat: '/playground',
  models: '/providers?section=models',
  calls: '/telemetry?tab=calls',
  costs: '/telemetry?tab=costs',
  agentos: '/settings?tab=api-keys',
}

const CATEGORY_COLORS: Record<string, string> = {
  storage: 'text-sky-400 bg-sky-500/10 border-sky-500/15',
  dev: 'text-emerald-400 bg-emerald-500/10 border-emerald-500/15',
  browser: 'text-primary-400 bg-primary-500/10 border-primary-500/15',
  data: 'text-amber-400 bg-amber-500/10 border-amber-500/15',
  automation: 'text-rose-400 bg-rose-500/10 border-rose-500/15',
}

function marketplaceIcon(category: string) {
  if (category === 'storage' || category === 'data') return DatabaseIcon
  if (category === 'browser') return CompassIcon
  if (category === 'automation') return ZapIcon
  if (category === 'dev') return WrenchIcon
  if (category === 'communication') return MessageSquareIcon
  return ServerIcon
}

export default function MCPGateway() {
  const isGuest = useIsGuest()
  // Tab lives in the URL, like Settings. Plain /mcp opens Your servers.
  const [searchParams, setSearchParams] = useSearchParams()
  const requested = searchParams.get('tab')
  const wsId = useWorkspaceId()
  const [prefill, setPrefill] = useState<MarketplacePrefill | null>(null)
  // Whether the user has any workspace at all: the MCP servers panel
  // needs it to tell a no-workspace user to create one instead of
  // pointing at a sidebar switcher that does not exist for them.
  const { data: workspaces } = useWorkspaces()
  const hasWorkspaces = Array.isArray(workspaces) && workspaces.length > 0

  const marketplaceQuery = useQuery({
    queryKey: keys.mcpMarketplace,
    queryFn: () => api.get('/mcp/marketplace').then((r) => r.data),
    staleTime: 30 * 60_000,
  })
  const serverList: MarketplaceServer[] = Array.isArray(marketplaceQuery.data) ? marketplaceQuery.data : []

  if (requested && MOVED_TABS[requested]) {
    return <Navigate to={MOVED_TABS[requested]} replace />
  }
  const tab: TabId = TABS.some((t) => t.id === requested) ? (requested as TabId) : 'servers'

  const copyServerConfig = async (server: MarketplaceServer) => {
    const lines = server.url
      ? [
          `# ${server.name}`,
          `# ${server.description}`,
          server.url,
          ...(server.auth_type === 'bearer' ? ['# auth: Bearer token (or {{secrets.NAME}})'] : []),
          ...(server.env_vars.length ? [`# env: ${server.env_vars.join(', ')}`] : []),
        ]
      : [
          `# ${server.name}`,
          `# ${server.description}`,
          `"${server.command}", ${server.args.map((a) => `"${a}"`).join(', ')}`,
          ...(server.env_vars.length ? [`# env: ${server.env_vars.join(', ')}`] : []),
        ]
    try {
      await navigator.clipboard.writeText(lines.join('\n'))
      toast.success('Config copied', `${server.name} config copied to clipboard.`)
    } catch {
      toast.error('Copy failed', 'Clipboard not available in this browser.')
    }
  }

  const addServer = (server: MarketplaceServer) => {
    setPrefill({
      name: server.name,
      url: server.url,
      transport: server.transport,
      auth_type: server.auth_type,
      command: server.command,
      args: server.args,
      env_vars: server.env_vars,
    })
    document.getElementById('mcp-servers-form')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="MCP"
        subtitle="Connect external MCP servers so their tools are available to agents in this workspace"
        icon={<CpuIcon size={19} className="text-primary-400" />}
      />

      {/* Tabs - shared animated pill treatment */}
      {TABS.length > 1 && <TabBar tabs={TABS} active={tab} onChange={(t) => setSearchParams({ tab: t })} ariaLabel="MCP sections" />}

      <p className="text-xs text-surface-500 -mt-2">
        Connecting an external client to AgentOS instead? That lives in{' '}
        <Link to={isGuest ? '/login?next=/settings%3Ftab%3Dapi-keys&reason=API+keys+need+an+account' : '/settings?tab=api-keys'} className="text-primary-400 hover:text-primary-300">Settings &gt; API Keys</Link>.
      </p>
      {isGuest && (
        <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
          Read-only demo. The example server below is disabled and not connected.{' '}
          <Link to="/login?next=/mcp&reason=Adding+MCP+servers+needs+an+account" className="text-primary-400 hover:underline">Sign in</Link>{' '}
          to add your own MCP servers.
        </p>
      )}

      {/* ── YOUR SERVERS ── */}
      {tab === 'servers' && (
        <div className="space-y-4">
          <CustomMcpServers wsId={wsId} hasWorkspaces={hasWorkspaces} prefill={prefill} onPrefillUsed={() => setPrefill(null)} />

          <div className="flex items-center gap-2">
            <h2 className="microlabel">Best open-source servers</h2>
            <span className="h-px flex-1 bg-white/[0.06]" />
            {/* No count while loading: the list starts empty, so "0
                available" flashes before the real count resolves. */}
            {marketplaceQuery.isLoading ? (
              <Skeleton className="h-5 w-20 rounded-full" />
            ) : (
              <span className="chip">{serverList.length} available</span>
            )}
          </div>
          <p className="text-xs text-surface-500 -mt-2">
            The best-maintained open-source MCP servers, verified against their upstream repos.{' '}
            {isGuest ? 'Sign in to add one. Copy config works as a guest.' : 'Add prefills the form above and runs Verify Connection; the custom form stays for any other server.'}
          </p>
          {marketplaceQuery.isLoading ? (
            <TabSkeleton cards={3} />
          ) : serverList.length === 0 ? (
            <EmptyState
              icon={<DatabaseIcon size={26} />}
              title="No servers available"
              description="The marketplace catalog is empty right now."
              action={
                <button onClick={() => marketplaceQuery.refetch()} className="btn-primary flex items-center gap-2 mx-auto">
                  Retry
                </button>
              }
            />
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              {serverList.map((server) => (
                <div key={server.id} className="group flex flex-col rounded-2xl bg-gradient-to-b from-surface-800/60 to-surface-800/25 border border-surface-700/25 hover:border-primary-500/25 hover:-translate-y-0.5 transition-all duration-200 p-5">
                  <div className="flex items-start justify-between mb-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/20 to-primary-500/15 border border-primary-500/15 flex items-center justify-center flex-shrink-0">
                        {(() => { const Icon = marketplaceIcon(server.category); return <Icon size={18} className="text-primary-400" /> })()}
                      </div>
                      <div className="min-w-0">
                        <p className="font-medium text-sm text-surface-100 truncate">{server.name}</p>
                        <span className={cn(
                          'inline-flex mt-1 px-2 py-0.5 rounded-full text-[10px] font-medium capitalize border',
                          CATEGORY_COLORS[server.category] || 'text-surface-400 bg-surface-800/60 border-surface-700/30',
                        )}>
                          {server.category}
                        </span>
                      </div>
                    </div>
                    {server.homepage && (
                      <a
                        href={server.homepage}
                        target="_blank"
                        rel="noreferrer"
                        className="icon-btn"
                        title="Open docs"
                      >
                        <GlobeIcon size={15} />
                      </a>
                    )}
                  </div>
                  <p className="text-xs text-surface-400 leading-relaxed mb-3 flex-1">{server.description}</p>
                  {(server.tools?.length ?? 0) > 0 && (
                    <div className="flex flex-wrap gap-1.5 mb-3">
                      {server.tools.slice(0, 6).map((t) => (
                        <span key={t} className="px-2 py-0.5 rounded-md text-[11px] bg-surface-800/60 text-surface-300 border border-surface-700/30 font-mono truncate max-w-full">
                          {t}
                        </span>
                      ))}
                      {server.tools.length > 6 && (
                        <span className="px-2 py-0.5 rounded-md text-[11px] bg-surface-800/60 text-surface-500 border border-surface-700/30 font-mono">
                          {'+'} {server.tools.length - 6} more
                        </span>
                      )}
                    </div>
                  )}
                  <div className="rounded-xl bg-surface-950/70 border border-surface-700/25 px-3 py-2.5 font-mono text-[11px] text-surface-300 break-all">
                    {server.url ? server.url : `${server.command} ${server.args.join(' ')}`}
                  </div>
                  {server.env_vars.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 mt-2">
                      {server.env_vars.map((env) => (
                        <span key={env} className="px-2 py-0.5 rounded-md text-[10px] bg-amber-500/8 text-amber-400/80 border border-amber-500/15 font-mono">
                          {env}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="flex gap-2 mt-3">
                    {isGuest ? (
                      <Link to="/login?next=/mcp&reason=Adding+MCP+servers+needs+an+account" className="btn-primary flex items-center justify-center gap-2 text-xs py-2">
                        <PlusIcon size={13} />
                        Sign in to add
                      </Link>
                    ) : (
                      <button
                        onClick={() => addServer(server)}
                        className="btn-primary flex items-center justify-center gap-2 text-xs py-2"
                      >
                        <PlusIcon size={13} />
                        Add
                      </button>
                    )}
                    <button
                      onClick={() => copyServerConfig(server)}
                      className="btn-secondary text-xs"
                    >
                      <CopyIcon size={13} />
                      Copy config
                      <ArrowRightIcon size={11} className="opacity-0 group-hover:opacity-100 -ml-1 transition-opacity" />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function TabSkeleton({ cards = 4 }: { cards?: number }) {
  return (
    <div className="space-y-4 animate-pulse" aria-busy="true">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        {Array.from({ length: cards }).map((_, i) => (
          <div key={i} className="h-32 rounded-2xl bg-surface-800/40 border border-surface-700/20" />
        ))}
      </div>
      <div className="grid gap-2">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="h-16 rounded-2xl bg-surface-800/40 border border-surface-700/20" />
        ))}
      </div>
    </div>
  )
}
