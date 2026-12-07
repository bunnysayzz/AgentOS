import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  DollarSignIcon, AlertTriangleIcon, ShieldIcon, TrendingUpIcon,
  SaveIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { fetchBudget, fetchCostBreakdown, fetchCostSummary } from '@/services/graphql'
import { apiErrorDetail } from '@/types/api'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'

interface BudgetSettings {
  monthly_limit_usd: number | null
  daily_limit_usd: number | null
  alert_threshold_pct: number
  hard_limit: boolean
  alert_webhook: string | null
}

interface CostData {
  total_cost_usd: number
  total_calls: number
  total_tokens: number
  by_model: Record<string, { calls: number; tokens: number; cost_usd: number }>
}

interface BreakdownRow {
  calls: number
  tokens: number
  cost_usd: number
}

interface CostBreakdown {
  total_cost_usd: number
  total_calls: number
  by_agent: Array<BreakdownRow & { agent_id: string }>
  by_user: Array<BreakdownRow & { user_id: string }>
}

interface BudgetCheck {
  budget: BudgetSettings
  monthly: CostData
  daily: CostData
  alerts: Array<{ type: string; limit: number; current: number; pct: number }>
  blocked: boolean
  per_agent?: Array<{ agent_id: string; limit: number; spent: number; blocked: boolean }>
  per_user?: Array<{ user_id: string; limit: number; spent: number; blocked: boolean }>
}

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
  const [editing, setEditing] = useState(false)
  const [form, setForm] = useState<BudgetSettings>({
    monthly_limit_usd: null,
    daily_limit_usd: null,
    alert_threshold_pct: 80,
    hard_limit: false,
    alert_webhook: null,
  })

  const { data: budgetData, isLoading } = useQuery({
    queryKey: keys.budget(wsId),
    queryFn: () => fetchBudget({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  const { data: monthlyCosts } = useQuery({
    queryKey: keys.budgetCosts(wsId, 'monthly'),
    queryFn: () => fetchCostSummary({ workspaceId: wsId, period: 'monthly' }),
    enabled: !!wsId,
  })

  const { data: dailyCosts } = useQuery({
    queryKey: keys.budgetCosts(wsId, 'daily'),
    queryFn: () => fetchCostSummary({ workspaceId: wsId, period: 'daily' }),
    enabled: !!wsId,
  })

  const { data: breakdown } = useQuery({
    queryKey: keys.budgetBreakdown(wsId, 'monthly'),
    queryFn: () => fetchCostBreakdown({ workspaceId: wsId, period: 'monthly' }),
    enabled: !!wsId,
  })

  const { mutate: updateBudget, isPending } = useMutation({
    mutationFn: (data: Partial<BudgetSettings>) =>
      api.patch(`/workspaces/${wsId}/budget`, data).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.budget(wsId) })
      toast.success('Budget updated', 'Your budget settings have been saved.')
      setEditing(false)
    },
    onError: (err: unknown) => toast.error('Update failed', apiErrorDetail(err)),
  })

  const budget: BudgetCheck | null = budgetData ?? null
  const monthly: CostData | null = monthlyCosts ?? null
  const daily: CostData | null = dailyCosts ?? null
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
      ? '—'
      : hasBudget
        ? 'Active'
        : 'Not set'
  const monthlyPct = monthlyLimit && monthly ? (monthly.total_cost_usd / monthlyLimit) * 100 : 0
  const dailyPct = dailyLimit && daily ? (daily.total_cost_usd / dailyLimit) * 100 : 0

  const startEdit = () => {
    setForm(budget?.budget || form)
    setEditing(true)
  }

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

      {/* Alerts Banner */}
      {budget?.alerts && budget.alerts.length > 0 && (
        <div className={cn(
          'p-4 rounded-xl border',
          budget.blocked ? 'bg-red-500/10 border-red-500/30' : 'bg-amber-500/10 border-amber-500/30',
        )}>
          <div className="flex items-center gap-3">
            <AlertTriangleIcon size={20} className={budget.blocked ? 'text-red-400' : 'text-amber-400'} />
            <div>
              <p className={cn('font-medium', budget.blocked ? 'text-red-300' : 'text-amber-300')}>
                {budget.blocked ? 'Budget exceeded - calls blocked' : 'Budget warning'}
              </p>
              {budget.alerts.map((alert, i) => (
                <p key={i} className="text-sm text-surface-400 mt-1">
                  {alert.type.includes('monthly') ? 'Monthly' : 'Daily'}: ${alert.current.toFixed(4)} / ${alert.limit} ({alert.pct}%)
                </p>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Cost Overview Cards */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="card">
          <DollarSignIcon size={18} className="text-emerald-400 mb-2" />
          <p className="text-2xl font-bold">${monthly?.total_cost_usd?.toFixed(4) || '0'}</p>
          <p className="text-xs text-surface-500">This Month</p>
        </div>
        <div className="card">
          <DollarSignIcon size={18} className="text-amber-400 mb-2" />
          <p className="text-2xl font-bold">${daily?.total_cost_usd?.toFixed(4) || '0'}</p>
          <p className="text-xs text-surface-500">Today</p>
        </div>
        <div className="card">
          <TrendingUpIcon size={18} className="text-blue-400 mb-2" />
          <p className="text-2xl font-bold">{monthly?.total_calls || 0}</p>
          <p className="text-xs text-surface-500">Calls This Month</p>
        </div>
        <div className="card">
          <ShieldIcon size={18} className={budget?.blocked ? 'text-red-400 mb-2' : hasBudget ? 'text-emerald-400 mb-2' : 'text-surface-500 mb-2'} />
          <p className="text-2xl font-bold">{budgetStatus}</p>
          <p className="text-xs text-surface-500">Budget Status</p>
        </div>
      </div>

      {/* Monthly Usage Bar */}
      {monthlyLimit && (
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium flex items-center gap-2">
              <TrendingUpIcon size={16} className="text-primary-400" />
              Monthly Usage
            </h3>
            <span className="text-sm text-surface-400">
              ${monthly?.total_cost_usd?.toFixed(4) || '0'} / ${monthlyLimit}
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
              ${daily?.total_cost_usd?.toFixed(4) || '0'} / ${dailyLimit}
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
          <div className="space-y-2">
            {Object.entries(monthly.by_model)
              .sort((a, b) => b[1].cost_usd - a[1].cost_usd)
              .map(([model, data]) => (
                <div key={model} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium">{model}</span>
                    <span className="chip text-[10px]">{data.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">${data.cost_usd.toFixed(6)}</p>
                    <p className="text-xs text-surface-500">{data.tokens.toLocaleString()} tokens</p>
                  </div>
                </div>
              ))}
          </div>
        </div>
      )}

      {/* Cost by Agent and User */}
      {costBreakdown && (costBreakdown.by_agent.length > 0 || costBreakdown.by_user.length > 0) && (
        <div className="grid md:grid-cols-2 gap-6">
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <DollarSignIcon size={16} className="text-emerald-400" />
              Cost by Agent (This Month)
            </h3>
            <div className="space-y-2">
              {costBreakdown.by_agent.map((row) => (
                <div key={row.agent_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium">{row.agent_id}</span>
                    <span className="chip text-[10px]">{row.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">${row.cost_usd.toFixed(6)}</p>
                    <p className="text-xs text-surface-500">{row.tokens.toLocaleString()} tokens</p>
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
              {costBreakdown.by_user.map((row) => (
                <div key={row.user_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center gap-3">
                    <span className="text-sm font-medium">{row.user_id}</span>
                    <span className="chip text-[10px]">{row.calls} calls</span>
                  </div>
                  <div className="text-right">
                    <p className="text-sm font-medium">${row.cost_usd.toFixed(6)}</p>
                    <p className="text-xs text-surface-500">{row.tokens.toLocaleString()} tokens</p>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Budget Configuration Modal */}
      {editing && (
        <CreateModal
          title="Configure Budget"
          wide
          onClose={() => setEditing(false)}
          footer={
            <>
              <button onClick={() => setEditing(false)} className="btn-secondary flex-1">Cancel</button>
              <button
                onClick={() => updateBudget(form)}
                disabled={isPending}
                className="btn-primary flex-1 flex items-center justify-center gap-2"
              >
                {isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><SaveIcon size={16} />Save Budget</>}
              </button>
            </>
          }
        >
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
                />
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
                />
              </div>

              {/* Alert Threshold */}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Alert at {form.alert_threshold_pct}% of budget</label>
                <input
                  type="range"
                  min="1"
                  max="100"
                  value={form.alert_threshold_pct}
                  onChange={(e) => setForm({ ...form, alert_threshold_pct: Number(e.target.value) })}
                  className="w-full"
                />
                <div className="flex justify-between text-xs text-surface-500 mt-1">
                  <span>1%</span>
                  <span>50%</span>
                  <span>100%</span>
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

              {/* Email alerts are not available: the app has no SMTP
                  transport, so no email field is collected. Webhook alerts
                  below are the supported path. */}
              <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/50">
                <p className="text-sm font-medium">Email alerts not available</p>
                <p className="text-xs text-surface-500 mt-0.5">
                  This deployment has no SMTP configured, so budget alerts cannot be emailed.
                  Use the webhook URL below instead.
                </p>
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
        </CreateModal>
      )}

      {/* Quick Setup if no budget configured */}
      {!isLoading && !monthlyLimit && !dailyLimit && !editing && (
        <EmptyState
          icon={<DollarSignIcon size={24} />}
          title="No budget configured"
          description="Set spending limits to avoid unexpected costs"
          action={<button onClick={startEdit} className="btn-primary">Configure Budget</button>}
        />
      )}
    </div>
  )
}
