import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import {
  ActivityIcon, ClockIcon, DollarSignIcon, MessageSquareIcon, PhoneIcon,
} from '@/components/Icons'
import api from '@/services/api'
import EmptyState from '@/components/EmptyState'
import { ProviderAvatar } from '@/components/ProviderIcon'
import { cn } from '@/utils/cn'
import { fmtUsd, providerColor, providerLabel } from '@/components/mcp/mcpUi'
import { keys } from '@/api/keys'
import { useIsGuest } from '@/utils/guest'
import { formatCostUsd } from '../../utils/cost'

interface Call { id: string; model_name: string; provider: string; prompt_tokens: number; completion_tokens: number; cost_usd: number; created_at: string; status: string }

/** Every LLM call the gateway tracked, newest first. Lives on the
 * Telemetry page now (calls are events); moved out of the MCP page. */
export default function McpCalls() {
  const isGuest = useIsGuest()
  const callsQuery = useQuery({
    queryKey: keys.mcpCalls,
    queryFn: () => api.get('/mcp/calls').then((r) => r.data),
    // The calls ledger is account data. Guests used to fire this and
    // get a raw 401 behind an empty state that said no calls yet.
    enabled: !isGuest,
  })

  const callList: Call[] = Array.isArray(callsQuery.data) ? callsQuery.data : []
  const totalTokens = callList.reduce((s, c) => s + (c.prompt_tokens || 0) + (c.completion_tokens || 0), 0)
  const totalCost = callList.reduce((s, c) => s + (c.cost_usd || 0), 0)
  // Newest call by created_at: the list below renders callList in the
  // same newest-first order the API returns, so the card must read the
  // same head row. The old code took callList.slice(-5).reverse(), which
  // is the five OLDEST rows, so the card showed the oldest call.
  const latestCall = callList.reduce<Call | undefined>(
    (max, c) => (!max || (c.created_at || '') > (max.created_at || '') ? c : max),
    undefined,
  )

  return (
    <div className="grid gap-3">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <StatCard icon={PhoneIcon} label="Total Calls" value={callList.length} sub="all time" color="from-primary-500 to-primary-600" />
        <StatCard icon={ActivityIcon} label="Total Tokens" value={totalTokens.toLocaleString()} sub="in + out" color="from-amber-500 to-amber-600" />
        <StatCard icon={DollarSignIcon} label="Total Cost" value={fmtUsd(totalCost)} sub={callList.length ? `avg ${formatCostUsd((totalCost / callList.length))} per call` : 'no calls yet'} color="from-emerald-500 to-emerald-600" />
        <StatCard icon={ClockIcon} label="Latest Call" value={latestCall ? latestCall.created_at?.slice(0, 10) : '-'} sub={latestCall?.model_name || 'no activity yet'} color="from-sky-500 to-sky-600" />
      </div>

      {isGuest ? (
        <EmptyState
          icon={<PhoneIcon size={26} />}
          title="Calls need an account"
          description="The LLM call ledger is account data, so guests do not see it in the demo. Sign in to see calls, tokens and cost together."
          action={
            <Link to="/login?next=/telemetry%3Ftab%3Dcalls&reason=Call+history+needs+an+account" className="btn-primary inline-flex w-fit items-center gap-2">
              Sign in to see calls
            </Link>
          }
        />
      ) : callsQuery.isLoading ? (
        <TabSkeleton />
      ) : callsQuery.isError ? (
        <EmptyState
          icon={<PhoneIcon size={26} />}
          title="Could not load calls"
          description="The call ledger did not answer. Try again in a moment."
          action={
            <button onClick={() => callsQuery.refetch()} className="btn-primary inline-flex w-fit items-center gap-2">
              Retry
            </button>
          }
        />
      ) : callList.length === 0 ? (
        <EmptyState
          icon={<PhoneIcon size={26} />}
          title="No calls yet"
          description="Start a chat or run an agent to see LLM calls tracked here."
          action={
            <Link to="/playground" className="btn-primary inline-flex w-fit items-center gap-2">
              <MessageSquareIcon size={15} />
              Open Playground
            </Link>
          }
        />
      ) : (
        <div className="grid gap-2">
          {callList.map((c) => (
            <div key={c.id} className="rounded-2xl bg-gradient-to-b from-surface-800/50 to-surface-800/25 border border-surface-700/25 hover:border-surface-600/40 transition-all duration-200 p-4 flex flex-wrap items-center justify-between gap-4 min-w-0">
              <div className="flex items-center gap-4 min-w-0">
                <ProviderAvatar provider={c.provider} color={providerColor(c.provider)} size="sm" />
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <p className="font-medium text-sm text-surface-100 truncate">{c.model_name}</p>
                    <StatusBadge status={c.status} />
                  </div>
                  <p className="text-xs text-surface-500 mt-0.5">
                    {providerLabel(c.provider)} · {((c.prompt_tokens || 0) + (c.completion_tokens || 0)).toLocaleString()} tokens
                  </p>
                </div>
              </div>
              <div className="text-right flex-shrink-0">
                <p className="text-sm font-semibold text-surface-100">{fmtUsd(c.cost_usd)}</p>
                <p className="text-xs text-surface-500 mt-0.5">{c.created_at?.slice(0, 10)}</p>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function StatCard({ icon: Icon, label, value, sub, color }: {
  icon: React.FC<{ size?: number; className?: string }>
  label: string; value: React.ReactNode; sub?: string
  color: string
}) {
  return (
    <div className="group relative rounded-2xl bg-gradient-to-b from-surface-800/60 to-surface-800/30 border border-surface-700/25 p-5 transition-all duration-200 hover:border-surface-600/40 hover:-translate-y-0.5">
      <div className="flex items-center justify-between mb-4">
        <div className={cn('w-10 h-10 rounded-xl bg-gradient-to-br flex items-center justify-center shadow-lg shadow-black/20', color)}>
          <Icon size={18} className="text-white" />
        </div>
      </div>
      <p className="text-2xl font-semibold tracking-tight text-surface-100">{value}</p>
      <p className="text-sm text-surface-400 mt-0.5">{label}</p>
      {sub && <p className="text-xs text-surface-500 mt-1">{sub}</p>}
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

function StatusBadge({ status }: { status: string }) {
  const s = status?.toLowerCase() || ''
  const styles =
    s === 'error' || s === 'failed'
      ? 'text-red-400 bg-red-500/10 border-red-500/20'
      : s === 'running' || s === 'pending'
        ? 'text-amber-400 bg-amber-500/10 border-amber-500/20'
        : 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
  const label = s === 'error' || s === 'failed' ? 'Failed' : s === 'running' || s === 'pending' ? 'Running' : 'Success'
  return (
    <span className={cn('inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border', styles)}>
      <span className={cn('w-1 h-1 rounded-full', s === 'error' || s === 'failed' ? 'bg-red-400' : s === 'running' || s === 'pending' ? 'bg-amber-400 animate-pulse' : 'bg-emerald-400')} />
      {label}
    </span>
  )
}
