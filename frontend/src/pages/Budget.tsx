import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  DollarSignIcon, AlertTriangleIcon, ShieldIcon, TrendingUpIcon,
  SaveIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { fetchBudget } from '@/services/graphql'
import { apiErrorDetail } from '@/types/api'
import { apiFieldErrors } from '@/utils/apiError'
import PageHeader from '@/components/PageHeader'
import GovernancePanel from '@/components/GovernancePanel'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import RequireWorkspace from '@/components/RequireWorkspace'
import { ListErrorCard, UpdatingBadge } from '@/components/StaleBadge'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceList } from '@/api/workspaces'
import { useAuthStore } from '@/stores/authStore'
import { useIsGuest } from '@/utils/guest'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { formatCostUsd } from '../utils/cost'

interface BudgetSettings {
  monthly_limit_usd: number | null
  daily_limit_usd: number | null
  alert_threshold_pct: number
  hard_limit: boolean
  alert_webhook: string | null
  per_agent_limits?: Record<string, number>
  per_user_limits?: Record<string, number>
}

interface CostData {
  start_date?: string
  total_cost_usd: number
  total_calls: number
  total_tokens: number
  by_model: Record<string, { calls: number; tokens: number; cost_usd: number }>
}

interface BreakdownRow {
  name: string
  calls: number
  tokens: number
  cost_usd: number
}

interface CostBreakdown {
  total_cost_usd: number
  total_calls: number
  completed_runs?: number
  cost_per_completed_run_usd?: number | null
  accepted_runs?: number
  rejected_runs?: number
  unmarked_completed_runs?: number
  cost_per_accepted_outcome_usd?: number | null
  by_agent: Array<BreakdownRow & {
    agent_id: string
    accepted_runs?: number
    cost_per_accepted_outcome_usd?: number | null
  }>
  by_user: Array<BreakdownRow & { user_id: string }>
  by_tool?: Array<BreakdownRow & { label: string }>
  by_outcome?: Array<BreakdownRow & { label: string }>
  by_trigger?: Array<BreakdownRow & { label: string }>
}

interface CapEntry {
  limit: number
  spent: number
  blocked: boolean
}

interface BudgetCheck {
  budget: BudgetSettings
  monthly: CostData
  daily: CostData
  alerts: Array<{ type: string; limit: number; current: number; pct?: number; agent_id?: string; user_id?: string }>
  blocked: boolean
  per_agent?: Array<CapEntry & { agent_id: string; name: string }>
  per_user?: Array<CapEntry & { user_id: string; name: string }>
  active_reservations?: { count: number; amount_usd: number }
}

// Alert types carry their scope in the name (monthly_*, daily_*,
// agent_*, user_*); the old label called anything non-monthly
// "Daily", so a blown per-agent cap read as a daily alert.
function alertLabel(alert: { type: string }): string {
  if (alert.type.includes('monthly')) return 'Monthly'
  if (alert.type.includes('daily')) return 'Daily'
  if (alert.type.includes('agent')) return 'Agent'
  if (alert.type.includes('user')) return 'User'
  return 'Budget'
}

// One formatter for every dollar figure on this page: the headline
// cards, the usage bars, the alerts, and the breakdowns must never
// disagree about the same spend. Sub-cent precision is kept (#411):
// a real cost never rounds to $0.00.
function formatSpend(n: number): string {
  return formatCostUsd(n, '$0.00')
}

// The demo workspace cap, offered as a one-click preset wherever this
// page lets a workspace set its limits.
const DEMO_CAP = { monthly_limit_usd: 25, daily_limit_usd: 5, hard_limit: true }

export default function Budget() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Budget" description="Select a workspace to manage budgets" wsId={wsId}>
      {(wsId) => <BudgetContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function BudgetContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const isGuest = useIsGuest()
  // Auth-scoped budget cache (#431), same rule as dashboard stats:
  // one session's spend snapshot never renders under another.
  const budgetAuthScope = isGuest ? 'guest' : user?.id ? `user:${user.id}` : 'signed-in'
  const workspaceList = useWorkspaceList()
  const workspaceName = workspaceList.find((ws) => ws.id === wsId)?.name
  const [editing, setEditing] = useState(false)
  const [budgetFieldErrors, setBudgetFieldErrors] = useState<Record<string, string>>({})
  // No cap yet means blank fields (#457): prefilling $25/$5 made a
  // workspace with no budget look capped, and saving without
  // touching anything silently set that cap. The one-click preset
  // button below still offers the demo cap on purpose.
  const [form, setForm] = useState<BudgetSettings>({
    monthly_limit_usd: null,
    daily_limit_usd: null,
    alert_threshold_pct: 80,
    hard_limit: false,
    alert_webhook: null,
    per_agent_limits: {},
    per_user_limits: {},
  })
  // Agent list for the per-agent cap picker in the modal. A cap needs
  // an agent to bind to; the select below only offers agents without
  // a cap yet.
  const [newAgentCapId, setNewAgentCapId] = useState('')
  const [newAgentCapLimit, setNewAgentCapLimit] = useState('')
  // Cap inputs keep a text draft until blur: the row only exists
  // while its key is in the form, so clearing the input must not
  // delete the cap before the new value is typed.
  const [agentCapDrafts, setAgentCapDrafts] = useState<Record<string, string>>({})
  const [userCapDrafts, setUserCapDrafts] = useState<Record<string, string>>({})
  const { data: agentsData } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const agents: Array<{ id: string; name: string }> = Array.isArray(agentsData)
    ? agentsData
    : (agentsData?.agents ?? [])

  const { data: budgetData, isLoading, isFetching: budgetIsFetching, isError: budgetIsError, refetch: refetchBudget } = useQuery({
    queryKey: keys.budget(wsId, budgetAuthScope),
    queryFn: () => fetchBudget({ workspaceId: wsId }),
    enabled: !!wsId,
    // #445: Today and the breakdown must read the same ledger state.
    // No stale window on either query, both refetch on mount.
    staleTime: 0,
    refetchOnMount: 'always',
  })

  // The headline stats read the monthly/daily totals straight off
  // the budget query: it already returns them, so the page used to
  // fire two extra cost-summary fetches for the same numbers and the
  // cards waited on that second round trip. While the budget is
  // still loading the cards show nothing instead of a confident 0
  // that flips once the real value lands.
  // Breakdown reads the REST twin: the GraphQL costBreakdown type
  // does not carry the accepted-outcome fields yet, and asking it
  // for fields it lacks would fail the whole query.
  const { data: breakdown, isError: breakdownIsError, refetch: refetchBreakdown } = useQuery({
    queryKey: keys.budgetBreakdown(wsId, 'monthly', budgetAuthScope),
    queryFn: () =>
      api
        .get<CostBreakdown>(`/workspaces/${wsId}/budget/costs/breakdown`, { params: { period: 'monthly' } })
        .then((r) => r.data),
    enabled: !!wsId,
    staleTime: 0,
    refetchOnMount: 'always',
  })

  const { mutate: updateBudget, isPending } = useMutation({
    mutationFn: (data: Partial<BudgetSettings>) =>
      api.patch(`/workspaces/${wsId}/budget`, data).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.budget(wsId) })
      toast.success('Budget updated', 'Your budget settings have been saved.')
      setEditing(false)
    },
    onError: (err: unknown) => {
      // Field-level detail (#439): a negative cap names its field in
      // the form, not just "Update failed" in a toast.
      setBudgetFieldErrors(apiFieldErrors(err))
      toast.error('Update failed', apiErrorDetail(err))
    },
  })

  const budget: BudgetCheck | null = budgetData ?? null
  const monthly: CostData | null = budget?.monthly ?? null
  const daily: CostData | null = budget?.daily ?? null
  const costBreakdown: CostBreakdown | null = breakdown ?? null


  const monthlyLimit = budget?.budget?.monthly_limit_usd
  const dailyLimit = budget?.budget?.daily_limit_usd
  // The status card and the empty state below must agree: a workspace
  // with no limits set has no budget, so the card reads "Not set"
  // instead of "Active". While the budget is still loading the card
  // shows nothing rather than a confident "Active" that flips once
  // the data lands.
  const hasBudget = !!(monthlyLimit || dailyLimit)
  const budgetStatus = budget?.blocked
    ? 'BLOCKED'
    : isLoading
      ? 'Loading…'
      : budgetIsError && !budget
        ? 'Error'
        : hasBudget
          ? 'Active'
          : 'Not set'
  const monthlyPct = monthlyLimit && monthly ? (monthly.total_cost_usd / monthlyLimit) * 100 : 0
  const dailyPct = dailyLimit && daily ? (daily.total_cost_usd / dailyLimit) * 100 : 0
  // The cap line states this workspace's own budget, never the demo
  // workspace's: a workspace with no limits set reads "No budget cap
  // set", one with limits reads its own numbers. While the budget is
  // still loading the line stays hidden rather than stating a cap
  // the data has not confirmed yet.
  const capParts: string[] = []
  if (monthlyLimit) capParts.push(`$${monthlyLimit}/month`)
  if (dailyLimit) capParts.push(`$${dailyLimit}/day`)
  const capText = capParts.length > 0
    ? `Capped at ${capParts.join(' and ')}, hard limit ${budget?.budget?.hard_limit ? 'on' : 'off'}.`
    : 'No budget cap set for this workspace.'

  const startEdit = () => {
    // Existing limits stay; anything unset stays blank. No cap is
    // a real state, not a $25/$5 default waiting to be saved.
    const current = budget?.budget
    setForm({
      monthly_limit_usd: current?.monthly_limit_usd ?? null,
      daily_limit_usd: current?.daily_limit_usd ?? null,
      alert_threshold_pct: current?.alert_threshold_pct ?? 80,
      hard_limit: current?.hard_limit ?? false,
      alert_webhook: current?.alert_webhook ?? null,
      per_agent_limits: Object.fromEntries(
        (budget?.per_agent ?? []).map((c) => [c.agent_id, c.limit]),
      ),
      per_user_limits: Object.fromEntries(
        (budget?.per_user ?? []).map((c) => [c.user_id, c.limit]),
      ),
    })
    setAgentCapDrafts(Object.fromEntries(
      (budget?.per_agent ?? []).map((c) => [c.agent_id, String(c.limit)]),
    ))
    setUserCapDrafts(Object.fromEntries(
      (budget?.per_user ?? []).map((c) => [c.user_id, String(c.limit)]),
    ))
    setEditing(true)
  }

  // Per-agent cap edits in the modal, kept in the form until Save.
  const setAgentCap = (agentId: string, limit: number | null) =>
    setForm((f) => {
      const next = { ...(f.per_agent_limits ?? {}) }
      if (limit === null || Number.isNaN(limit)) delete next[agentId]
      else next[agentId] = limit
      return { ...f, per_agent_limits: next }
    })
  const setUserCap = (userId: string, limit: number | null) =>
    setForm((f) => {
      const next = { ...(f.per_user_limits ?? {}) }
      if (limit === null || Number.isNaN(limit)) delete next[userId]
      else next[userId] = limit
      return { ...f, per_user_limits: next }
    })
  const addAgentCap = () => {
    const limit = Number(newAgentCapLimit)
    if (!newAgentCapId || !Number.isFinite(limit) || limit <= 0) return
    setAgentCap(newAgentCapId, limit)
    setAgentCapDrafts((d) => ({ ...d, [newAgentCapId]: String(limit) }))
    setNewAgentCapId('')
    setNewAgentCapLimit('')
  }

  // Commit a cap draft on blur: a valid number saves, anything else
  // reverts to the stored limit instead of deleting the cap.
  const commitAgentCap = (agentId: string) => {
    const draft = agentCapDrafts[agentId]
    const limit = Number(draft)
    if (draft !== undefined && draft !== '' && Number.isFinite(limit) && limit > 0) {
      setAgentCap(agentId, limit)
      setAgentCapDrafts((d) => ({ ...d, [agentId]: String(limit) }))
    } else {
      setAgentCapDrafts((d) => ({ ...d, [agentId]: String(form.per_agent_limits?.[agentId] ?? '') }))
    }
  }
  const commitUserCap = (userId: string) => {
    const draft = userCapDrafts[userId]
    const limit = Number(draft)
    if (draft !== undefined && draft !== '' && Number.isFinite(limit) && limit > 0) {
      setUserCap(userId, limit)
      setUserCapDrafts((d) => ({ ...d, [userId]: String(limit) }))
    } else {
      setUserCapDrafts((d) => ({ ...d, [userId]: String(form.per_user_limits?.[userId] ?? '') }))
    }
  }
  const removeAgentCap = (agentId: string) => {
    setAgentCap(agentId, null)
    setAgentCapDrafts((d) => {
      const next = { ...d }
      delete next[agentId]
      return next
    })
  }
  const removeUserCap = (userId: string) => {
    setUserCap(userId, null)
    setUserCapDrafts((d) => {
      const next = { ...d }
      delete next[userId]
      return next
    })
  }

  // One click applies the demo cap ($25/month, $5/day, hard limit on)
  // without opening the form: the empty state and the modal share it.
  const applyDemoCap = () => updateBudget({ ...form, ...DEMO_CAP })

  return (
    <div className="space-y-6">
      <PageHeader
        title="Budget & Cost Alerts"
        subtitle="Set spending limits and get notified when approaching them"
        workspacePicker
        actions={
          !editing ? (
            <button onClick={startEdit} className="btn-primary flex items-center gap-2">
              <DollarSignIcon size={16} />Configure Budget
            </button>
          ) : undefined
        }
      />

      {/* This workspace's own cap, from its budget: the demo
          workspace's $25/month, $5/day cap used to be hardcoded here,
          so Personal showed the demo's numbers. */}
      {!isLoading && !(budgetIsError && !budget) && (
        <p className="text-xs text-surface-500">
          {capText}
        </p>
      )}
      {budgetIsFetching && budget && <UpdatingBadge onRetry={() => { void refetchBudget(); void refetchBreakdown() }} />}

      {/* Whose numbers these are and since when (#431): a healed or
          switched selection must never read as another workspace's
          zeros, so the workspace name and the monthly period start
          sit with the totals. */}
      {(workspaceName || monthly?.start_date) && (
        <p className="text-xs text-surface-500" data-testid="budget-workspace-period">
          {workspaceName ? `Workspace: ${workspaceName}` : 'Workspace'}
          {monthly?.start_date
            ? ` · monthly period from ${new Date(monthly.start_date).toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric', timeZone: 'UTC' })}`
            : ''}
        </p>
      )}
      {/* Window definitions (#538): every number on this page is
          calendar month or today in UTC. Telemetry counts the last
          7 days and the dashboard the last 30 days, so those totals
          differ on purpose, not by error. */}
      <p className="text-xs text-surface-500" data-testid="budget-window-definitions">
        Windows: This Month is the calendar month in UTC from the 1st. Today is the current UTC day.
        Telemetry shows the last 7 days and the dashboard the last 30 days, so their call counts will not match this page.
        Failed provider attempts are excluded from every count here.
      </p>

      {/* #424: a failed budget query used to flip the page to a fake
          $0.00 / 0 calls / Not set. Error is its own state with a
          retry; cached data, when there is any, stays but is flagged. */}
      {budgetIsError && !budget && (
        <ListErrorCard
          title="Could not load the budget"
          description="Spend and limits could not be loaded, so nothing here is shown as zero. Try again in a moment."
          onRetry={() => { void refetchBudget(); void refetchBreakdown() }}
        />
      )}
      {budgetIsError && budget && (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <span>Budget refresh failed. Showing the last loaded numbers.</span>
          <button type="button" className="btn-secondary ml-auto" onClick={() => void refetchBudget()}>Retry</button>
        </div>
      )}
      {breakdownIsError && !costBreakdown && (
        <ListErrorCard
          title="Could not load the cost breakdown"
          description={budget
            ? 'The per-agent and per-user split could not be loaded. The totals above are unaffected.'
            : 'The per-agent and per-user split could not be loaded, and the totals above failed too, so nothing here is shown as zero.'}
          onRetry={() => void refetchBreakdown()}
        />
      )}
      {breakdownIsError && costBreakdown && (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-200">
          <span>Cost breakdown refresh failed. Showing the last loaded split.</span>
          <button type="button" className="btn-secondary ml-auto" onClick={() => void refetchBreakdown()}>Retry</button>
        </div>
      )}

      {/* Alerts Banner */}
      {budget?.alerts && budget.alerts.length > 0 && (
        <div className={cn(
          'p-5 rounded-2xl border',
          budget.blocked ? 'bg-red-500/10 border-red-500/30' : 'bg-amber-500/10 border-amber-500/30',
        )}>
          <div className="flex items-center gap-3">
            <AlertTriangleIcon size={20} className={budget.blocked ? 'text-red-400' : 'text-amber-400'} />
            <div>
              <p className={cn('font-medium', budget.blocked ? 'text-red-300' : 'text-amber-300')}>
                {budget.blocked ? 'Budget exceeded - calls blocked' : 'Budget warning'}
              </p>
              {budget.alerts.map((alert, i) => {
                const capName = alert.agent_id
                  ? (budget.per_agent ?? []).find((c) => c.agent_id === alert.agent_id)?.name
                  : alert.user_id
                    ? (budget.per_user ?? []).find((c) => c.user_id === alert.user_id)?.name
                    : undefined
                return (
                  <p key={i} className="text-sm text-surface-400 mt-1">
                    {alertLabel(alert)}{capName ? ` (${capName})` : ''}: {formatSpend(alert.current)} / ${alert.limit}
                    {alert.pct != null ? ` (${alert.pct}%)` : ''}
                  </p>
                )
              })}
            </div>
          </div>
        </div>
      )}

      {/* Cost Overview Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="card">
          <DollarSignIcon size={18} className="text-emerald-400 mb-2" />
          <p className="text-2xl font-bold" aria-busy={isLoading}>{isLoading ? <span className="text-base text-surface-500">Loading…</span> : (budgetIsError && !monthly) ? '—' : formatSpend(monthly?.total_cost_usd ?? 0)}</p>
          <p className="text-xs text-surface-500">This Month</p>
        </div>
        <div className="card">
          <DollarSignIcon size={18} className="text-amber-400 mb-2" />
          <p className="text-2xl font-bold" aria-busy={isLoading}>{isLoading ? <span className="text-base text-surface-500">Loading…</span> : (budgetIsError && !daily) ? '—' : formatSpend(daily?.total_cost_usd ?? 0)}</p>
          <p className="text-xs text-surface-500">Today (UTC)</p>
        </div>
        <div className="card">
          <TrendingUpIcon size={18} className="text-blue-400 mb-2" />
          <p className="text-2xl font-bold" aria-busy={isLoading}>{isLoading ? <span className="text-base text-surface-500">Loading…</span> : (budgetIsError && !monthly) ? '—' : (monthly?.total_calls || 0)}</p>
          <p className="text-xs text-surface-500">Calls This Month</p>
        </div>
        <div className="card">
          <ShieldIcon size={18} className={budget?.blocked ? 'text-red-400 mb-2' : hasBudget ? 'text-emerald-400 mb-2' : 'text-surface-500 mb-2'} />
          <p className="text-2xl font-bold" aria-busy={isLoading}>{isLoading ? <span className="text-base text-surface-500">{budgetStatus}</span> : budgetStatus}</p>
          <p className="text-xs text-surface-500">Budget Status</p>
        </div>
      </div>

      {/* Cost per accepted outcome: what one accepted result really
          costs once failed and rejected spend is counted. */}
      {costBreakdown && (
        <div className="card" data-testid="cost-per-accepted-outcome">
          <p className="text-2xl font-bold">
            {costBreakdown.cost_per_accepted_outcome_usd != null
              ? formatSpend(costBreakdown.cost_per_accepted_outcome_usd)
              : '-'}
          </p>
          <p className="text-xs text-surface-500">Cost per accepted outcome (This Month)</p>
          <p className="text-xs text-surface-500 mt-1">
            Total spend including failed runs, divided by runs marked accepted.
            {(costBreakdown.accepted_runs ?? 0) === 0
              ? ' No runs marked accepted yet, so there is no number to show.'
              : ` ${costBreakdown.accepted_runs} accepted, ${costBreakdown.rejected_runs ?? 0} rejected, ${costBreakdown.unmarked_completed_runs ?? 0} completed unmarked.`}
          </p>
        </div>
      )}

      {/* Monthly Usage Bar */}
      {monthlyLimit && (
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium flex items-center gap-2">
              <TrendingUpIcon size={16} className="text-primary-400" />
              Monthly Usage
            </h3>
            <span className="text-sm text-surface-400">
              {formatSpend(monthly?.total_cost_usd ?? 0)} / ${monthlyLimit}
            </span>
          </div>
          <div className="h-3 rounded-full bg-surface-800 overflow-hidden">
            <div
              className={cn(
                'h-full rounded-full transition-all duration-500',
                monthlyPct >= 100 ? 'bg-red-500' : monthlyPct >= 80 ? 'bg-amber-500' : 'bg-emerald-500',
              )}
              style={{ width: `${Math.min(monthlyPct, 100)}%` }}
            />
          </div>
          <p className="text-xs text-surface-500 mt-2">{monthlyPct.toFixed(1)}% used</p>
        </div>
      )}

      {/* Daily Usage Bar */}
      {dailyLimit && (
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium flex items-center gap-2">
              <TrendingUpIcon size={16} className="text-amber-400" />
              Daily Usage
            </h3>
            <span className="text-sm text-surface-400">
              {formatSpend(daily?.total_cost_usd ?? 0)} / ${dailyLimit}
            </span>
          </div>
          <div className="h-3 rounded-full bg-surface-800 overflow-hidden">
            <div
              className={cn(
                'h-full rounded-full transition-all duration-500',
                dailyPct >= 100 ? 'bg-red-500' : dailyPct >= 80 ? 'bg-amber-500' : 'bg-emerald-500',
              )}
              style={{ width: `${Math.min(dailyPct, 100)}%` }}
            />
          </div>
          <p className="text-xs text-surface-500 mt-2">{dailyPct.toFixed(1)}% used</p>
        </div>
      )}

      {/* Cost by Model */}
      {monthly && Object.keys(monthly.by_model || {}).length > 0 && (
        <div className="glass-panel p-5">
          <h3 className="font-medium mb-3 flex items-center gap-2">
            <DollarSignIcon size={16} className="text-emerald-400" />
            Cost by Model (This Month)
          </h3>
          <p className="text-xs text-surface-500 mb-3" data-testid="budget-model-reconciliation">
            {(() => {
              const rows = Object.values(monthly.by_model || {})
              const rowCalls = rows.reduce((sum, r) => sum + r.calls, 0)
              const rowCost = rows.reduce((sum, r) => sum + r.cost_usd, 0)
              return rowCalls === monthly.total_calls
                ? `Model rows total ${rowCalls} calls and ${formatSpend(rowCost)}, the same calendar-month window as the headline above.`
                : `Model rows total ${rowCalls} calls and ${formatSpend(rowCost)} in the calendar-month window. The headline counts ${monthly.total_calls} calls; the difference is calls with no model recorded.`
            })()}
          </p>
          <div className="space-y-2">
            {Object.entries(monthly.by_model)
              .sort((a, b) => b[1].cost_usd - a[1].cost_usd)
              .map(([model, data]) => (
                <div key={model} className="flex items-center justify-between gap-3 py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3 min-w-0">
                    <span className="text-sm font-medium truncate" title={model}>{model}</span>
                    <span className="chip text-[10px] shrink-0">{data.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">{formatSpend(data.cost_usd)}</p>
                    <p className="text-xs text-surface-500">{`${data.tokens.toLocaleString()} tokens`}</p>
                  </div>
                </div>
              ))}
          </div>
        </div>
      )}

      {/* Cost by Agent and User */}
      {costBreakdown && monthly && (
        <p className="text-xs text-surface-500" data-testid="budget-breakdown-reconciliation">
          Breakdown window: calendar month in UTC, same as the headline.
          Breakdown totals {costBreakdown.total_calls} calls and {formatSpend(costBreakdown.total_cost_usd)};
          headline totals {monthly.total_calls} calls and {formatSpend(monthly.total_cost_usd)}.
          {costBreakdown.total_calls === monthly.total_calls
            ? ' They agree.'
            : ' They were read moments apart, so a run finishing between the two reads moves one first.'}
        </p>
      )}
      {costBreakdown && ((costBreakdown.by_agent?.length ?? 0) > 0 || (costBreakdown.by_user?.length ?? 0) > 0) && (
        <div className="grid md:grid-cols-2 gap-6">
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <DollarSignIcon size={16} className="text-emerald-400" />
              Cost by Agent (This Month)
            </h3>
            <div className="space-y-2">
              {(costBreakdown.by_agent ?? []).map((row) => (
                <div key={row.agent_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium truncate" title={row.name || row.agent_id}>{row.name || row.agent_id}</span>
                    <span className="chip text-[10px]">{row.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">{formatSpend(row.cost_usd)}</p>
                    <p className="text-xs text-surface-500">{`${row.tokens.toLocaleString()} tokens`}</p>
                    <p className="text-xs text-surface-500">
                      {row.accepted_runs ?? 0} accepted ·{' '}
                      {row.cost_per_accepted_outcome_usd != null
                        ? `${formatSpend(row.cost_per_accepted_outcome_usd)} per accepted`
                        : '- per accepted'}
                    </p>
                  </div>
                </div>
              ))}
            </div>
          </div>
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <DollarSignIcon size={16} className="text-emerald-400" />
              Cost by User (This Month)
            </h3>
            <div className="space-y-2">
              {(costBreakdown.by_user ?? []).map((row) => (
                <div key={row.user_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium truncate" title={row.name || row.user_id}>{row.name || row.user_id}</span>
                    <span className="chip text-[10px]">{row.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">{formatSpend(row.cost_usd)}</p>
                    <p className="text-xs text-surface-500">{`${row.tokens.toLocaleString()} tokens`}</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Cost attribution: which tools, outcomes and triggers the
          spend belongs to, from the same ledger. Tool rows split a
          call evenly across the tools it invoked. */}
      {costBreakdown && ((costBreakdown.by_tool?.length ?? 0) > 0 || (costBreakdown.by_outcome?.length ?? 0) > 0) && (
        <div className="space-y-6">
          {costBreakdown.cost_per_completed_run_usd != null && (
            <p className="text-sm text-surface-400" data-testid="cost-per-completed-run">
              {formatSpend(costBreakdown.cost_per_completed_run_usd)} per completed run
              {' '}({costBreakdown.completed_runs ?? 0} completed this month)
            </p>
          )}
          <div className="grid md:grid-cols-3 gap-6">
            {([
              ['Cost by Tool (This Month)', costBreakdown.by_tool ?? []],
              ['Cost by Outcome (This Month)', costBreakdown.by_outcome ?? []],
              ['Cost by Trigger (This Month)', costBreakdown.by_trigger ?? []],
            ] as const).map(([title, rows]) => (
              <div key={title} className="glass-panel p-5">
                <h3 className="font-medium mb-3 flex items-center gap-2">
                  <DollarSignIcon size={16} className="text-emerald-400" />
                  {title}
                </h3>
                <div className="space-y-2">
                  {rows.map((row) => (
                    <div key={row.label} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                      <div className="flex items-center gap-3 min-w-0">
                        <span className="text-sm font-medium truncate" title={row.name || row.label}>{row.name || row.label}</span>
                        <span className="chip text-[10px]">{row.calls} calls</span>
                      </div>
                      <div className="text-right">
                        <p className="text-sm font-medium">{formatSpend(row.cost_usd)}</p>
                        <p className="text-xs text-surface-500">{`${row.tokens.toLocaleString()} tokens`}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {(budget?.active_reservations?.count ?? 0) > 0 && (
        <p className="text-sm text-surface-400" data-testid="active-reservations">
          {budget!.active_reservations!.count} running call(s) have reserved{' '}
          {formatSpend(budget!.active_reservations!.amount_usd)} against the cap.
          Reserved money counts until the call finishes, so parallel runs cannot race past the limit.
        </p>
      )}

      {/* Per-agent and per-user caps: monthly limits that bind one
          agent or user only. They used to be API-only and invisible
          here even though the page already fetched them; the limits
          are edited in Configure Budget below. */}
      {(budget?.per_agent?.length || budget?.per_user?.length) ? (
        <div className="grid md:grid-cols-2 gap-6">
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <DollarSignIcon size={16} className="text-emerald-400" />
              Per-Agent Caps (This Month)
            </h3>
            <div className="space-y-2">
              {(budget.per_agent ?? []).map((cap) => (
                <div key={cap.agent_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium">{cap.name || cap.agent_id}</span>
                    {cap.blocked && <span className="chip text-[10px] !text-red-300 !border-red-500/30">blocked</span>}
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">{`${formatSpend(cap.spent)} spent / $${cap.limit} limit`}</p>
                  </div>
                </div>
              ))}
              {(budget.per_agent ?? []).length === 0 && (
                <p className="text-sm text-surface-500">No per-agent caps set.</p>
              )}
            </div>
          </div>
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <DollarSignIcon size={16} className="text-emerald-400" />
              Per-User Caps (This Month)
            </h3>
            <div className="space-y-2">
              {(budget.per_user ?? []).map((cap) => (
                <div key={cap.user_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium">{cap.name || cap.user_id}</span>
                    {cap.blocked && <span className="chip text-[10px] !text-red-300 !border-red-500/30">blocked</span>}
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">{`${formatSpend(cap.spent)} spent / $${cap.limit} limit`}</p>
                  </div>
                </div>
              ))}
              {(budget.per_user ?? []).length === 0 && (
                <p className="text-sm text-surface-500">No per-user caps set.</p>
              )}
            </div>
          </div>
        </div>
      ) : null}

      {/* Budget Configuration Modal */}
      {editing && (
        <CreateModal
          title="Configure Budget"
          wide
          onClose={() => setEditing(false)}
          footer={
            <>
              <button onClick={() => setEditing(false)} className="btn-secondary">Cancel</button>
              <button
                onClick={() => {
                  const errors: Record<string, string> = {}
                  if (form.monthly_limit_usd != null && !(form.monthly_limit_usd >= 0)) {
                    errors.monthly_limit_usd = 'Monthly limit must be 0 or more. Leave it empty for unlimited.'
                  }
                  if (form.daily_limit_usd != null && !(form.daily_limit_usd >= 0)) {
                    errors.daily_limit_usd = 'Daily limit must be 0 or more. Leave it empty for unlimited.'
                  }
                  setBudgetFieldErrors(errors)
                  if (Object.keys(errors).length === 0) updateBudget(form)
                }}
                disabled={isPending}
                className="btn-primary flex items-center justify-center gap-2"
              >
                {isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><SaveIcon size={16} />Save Budget</>}
              </button>
            </>
          }
        >
              {/* One click sets the demo cap: $25/month, $5/day, hard
                  limit on. The fields below stay for a custom limit. */}
              <button
                onClick={applyDemoCap}
                disabled={isPending}
                className="btn-secondary w-full flex items-center justify-center gap-2 text-sm"
              >
                <DollarSignIcon size={16} />Set a $25/month cap
              </button>

              {/* Monthly Limit */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Monthly Spending Limit ($)</label>
                <input
                  type="number"
                  placeholder="Leave empty for unlimited"
                  value={form.monthly_limit_usd ?? ''}
                  onChange={(e) => setForm({ ...form, monthly_limit_usd: e.target.value ? Number(e.target.value) : null })}
                  className="input-field"
                  min="0"
                  step="0.01"
                  aria-invalid={!!budgetFieldErrors.monthly_limit_usd}
                />
                {budgetFieldErrors.monthly_limit_usd && (
                  <p className="text-xs text-red-400 mt-1" role="alert">{budgetFieldErrors.monthly_limit_usd}</p>
                )}
              </div>

              {/* Daily Limit */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Daily Spending Limit ($)</label>
                <input
                  type="number"
                  placeholder="Leave empty for unlimited"
                  value={form.daily_limit_usd ?? ''}
                  onChange={(e) => setForm({ ...form, daily_limit_usd: e.target.value ? Number(e.target.value) : null })}
                  className="input-field"
                  min="0"
                  step="0.01"
                  aria-invalid={!!budgetFieldErrors.daily_limit_usd}
                />
                {budgetFieldErrors.daily_limit_usd && (
                  <p className="text-xs text-red-400 mt-1" role="alert">{budgetFieldErrors.daily_limit_usd}</p>
                )}
              </div>

              {/* Alert Threshold */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Alert at {form.alert_threshold_pct}% of budget</label>
                <div className="flex gap-2">
                  {[50, 80, 100].map((pct) => (
                    <button
                      key={pct}
                      type="button"
                      onClick={() => setForm({ ...form, alert_threshold_pct: pct })}
                      className={cn(
                        'px-4 py-1.5 rounded-lg text-xs font-medium border transition-all',
                        form.alert_threshold_pct === pct
                          ? 'bg-primary-500/20 text-primary-400 border-primary-500/30'
                          : 'bg-surface-800/50 text-surface-400 border-surface-700/30 hover:bg-surface-800',
                      )}
                    >
                      {pct}%
                    </button>
                  ))}
                </div>
              </div>

              {/* Hard Limit Toggle */}
              <div className="flex items-center justify-between p-3 rounded-xl bg-surface-800/50">
                <div>
                  <p className="font-medium text-sm">Hard Limit</p>
                  <p className="text-xs text-surface-500">Block API calls when budget exceeded</p>
                </div>
                <button
                  onClick={() => setForm({ ...form, hard_limit: !form.hard_limit })}
                  className={cn(
                    'w-12 h-6 rounded-full transition-all',
                    form.hard_limit ? 'bg-emerald-500' : 'bg-surface-700',
                  )}
                >
                  <div className={cn(
                    'w-5 h-5 rounded-full bg-white transition-transform',
                    form.hard_limit ? 'translate-x-6' : 'translate-x-0.5',
                  )} />
                </button>
              </div>

              {/* Webhook URL */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Alert Webhook URL</label>
                <input
                  type="url"
                  placeholder="https://hooks.slack.com/..."
                  value={form.alert_webhook ?? ''}
                  onChange={(e) => setForm({ ...form, alert_webhook: e.target.value || null })}
                  className="input-field"
                />
                <p className="text-xs text-surface-500 mt-1">POST budget alerts to this URL</p>
              </div>

              {/* Per-agent caps: a monthly limit that binds one agent
                  only. Other agents keep running when one hits its cap;
                  enforcement is the guardrail reservation, this is the
                  control for it. */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Per-Agent Caps ($/month)</label>
                <div className="space-y-2">
                  {Object.entries(form.per_agent_limits ?? {}).map(([agentId, limit]) => (
                    <div key={agentId} className="flex items-center gap-2">
                      <span className="text-sm flex-1 truncate">
                        {agents.find((a) => a.id === agentId)?.name ?? (budget?.per_agent ?? []).find((c) => c.agent_id === agentId)?.name ?? agentId}
                      </span>
                      <input
                        type="number"
                        aria-label={`Cap for ${agentId}`}
                        value={agentCapDrafts[agentId] ?? String(limit)}
                        min="0"
                        step="0.01"
                        onChange={(e) =>
                          setAgentCapDrafts((d) => ({ ...d, [agentId]: e.target.value }))
                        }
                        onBlur={() => commitAgentCap(agentId)}
                        className="input-field w-28"
                      />
                      <button type="button" onClick={() => removeAgentCap(agentId)} className="btn-secondary !px-2 !py-1 text-xs">Remove</button>
                    </div>
                  ))}
                  <div className="flex items-center gap-2">
                    <select
                      aria-label="Agent to cap"
                      value={newAgentCapId}
                      onChange={(e) => setNewAgentCapId(e.target.value)}
                      className="input-field flex-1"
                    >
                      <option value="">Add an agent…</option>
                      {agents
                        .filter((a) => !(a.id in (form.per_agent_limits ?? {})))
                        .map((a) => (
                          <option key={a.id} value={a.id}>{a.name}</option>
                        ))}
                    </select>
                    <input
                      type="number"
                      aria-label="New cap limit"
                      placeholder="$"
                      value={newAgentCapLimit}
                      min="0"
                      step="0.01"
                      onChange={(e) => setNewAgentCapLimit(e.target.value)}
                      className="input-field w-28"
                    />
                    <button type="button" onClick={addAgentCap} disabled={!newAgentCapId || !newAgentCapLimit} className="btn-secondary !px-2 !py-1 text-xs">Add</button>
                  </div>
                </div>
                <p className="text-xs text-surface-500 mt-1">A capped agent is blocked at its own limit; everyone else keeps running.</p>
              </div>

              {/* Per-user caps: same shape as per-agent. Adding a new
                  user cap needs a member picker the UI does not have
                  yet, so new user caps are still API-only; existing
                  ones are editable here. */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Per-User Caps ($/month)</label>
                <div className="space-y-2">
                  {Object.entries(form.per_user_limits ?? {}).map(([userId, limit]) => (
                    <div key={userId} className="flex items-center gap-2">
                      <span className="text-sm flex-1 truncate">
                        {(budget?.per_user ?? []).find((c) => c.user_id === userId)?.name ?? userId}
                      </span>
                      <input
                        type="number"
                        aria-label={`Cap for ${userId}`}
                        value={userCapDrafts[userId] ?? String(limit)}
                        min="0"
                        step="0.01"
                        onChange={(e) =>
                          setUserCapDrafts((d) => ({ ...d, [userId]: e.target.value }))
                        }
                        onBlur={() => commitUserCap(userId)}
                        className="input-field w-28"
                      />
                      <button type="button" onClick={() => removeUserCap(userId)} className="btn-secondary !px-2 !py-1 text-xs">Remove</button>
                    </div>
                  ))}
                  {Object.keys(form.per_user_limits ?? {}).length === 0 && (
                    <p className="text-xs text-surface-500">No per-user caps set.</p>
                  )}
                </div>
              </div>
        </CreateModal>
      )}

      <GovernancePanel wsId={wsId} />

      {/* Quick Setup if no budget configured */}
      {!isLoading && !budgetIsError && !monthlyLimit && !dailyLimit && !editing && (
        <EmptyState
          icon={<DollarSignIcon size={24} />}
          title="No budget configured"
          description="Set a spending limit for this workspace to control costs"
          action={<button onClick={applyDemoCap} className="btn-primary">Set the $25/month cap</button>}
        />
      )}
    </div>
  )
}
