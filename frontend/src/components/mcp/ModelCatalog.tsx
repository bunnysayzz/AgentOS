import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ActivityIcon, CheckCircleIcon, CpuIcon, DatabaseIcon,
  DollarSignIcon, RefreshCwIcon,
} from '@/components/Icons'
import api from '@/services/api'
import EmptyState from '@/components/EmptyState'
import { ProviderAvatar } from '@/components/ProviderIcon'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { fmtUsd, providerColor, providerLabel } from '@/components/mcp/mcpUi'
import { keys } from '@/api/keys'

interface Model { id: string; model_name: string; provider: string; input_price_per_1k: number; output_price_per_1k: number; is_active: boolean }

/** The model catalog: every model the gateway can route to, with the
 * seed button that loads the defaults. Lives on the Providers page now
 * (models belong with providers); moved out of the MCP page. */
export default function ModelCatalog() {
  const qc = useQueryClient()

  const modelsQuery = useQuery({
    queryKey: keys.mcpModels(),
    queryFn: () => api.get('/mcp/models').then((r) => r.data),
  })
  // Cost summary, not the recent-calls list (#492): /mcp/calls
  // defaults to the latest 50, and labelling that "all time" made
  // Providers read 50 calls while Budget read 52 for the month.
  const callsQuery = useQuery({
    queryKey: keys.mcpCosts,
    queryFn: () => api.get('/mcp/costs', { params: { days: 30 } }).then((r) => r.data),
  })

  const { mutate: seedModels, isPending: seeding } = useMutation({
    mutationFn: () => api.post('/mcp/models/seed').then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.mcpModels() })
      qc.invalidateQueries({ queryKey: keys.mcpCosts })
      toast.success('Models seeded', 'Default LLM models loaded.')
    },
  })

  const modelList: Model[] = modelsQuery.data?.models || (Array.isArray(modelsQuery.data) ? modelsQuery.data : [])
  const summary = callsQuery.data?.summary ?? {}
  const totalCalls = typeof summary.total_calls === 'number' ? summary.total_calls : 0
  const totalTokens = typeof summary.total_tokens === 'number' ? summary.total_tokens : 0
  const totalCost = typeof summary.total_cost_usd === 'number' ? summary.total_cost_usd : 0
  const activeModels = modelList.filter((m) => m.is_active).length
  // While either query is still loading the counts are unknown, not
  // zero: "0 Total Models / 0 Active" on first paint reads as an empty
  // catalog and then jumps to 12 / 12 when the data lands.
  const countsLoading = modelsQuery.isLoading || callsQuery.isLoading

  return (
    <div className="grid gap-3">
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <StatCard icon={CpuIcon} label="Total Models" value={countsLoading ? '…' : modelList.length} sub="in the catalog" color="from-primary-500 to-primary-600" />
        <StatCard icon={CheckCircleIcon} label="Active" value={countsLoading ? '…' : activeModels} sub="ready to route" color="from-emerald-500 to-emerald-600" />
        <StatCard icon={ActivityIcon} label="Total Calls" value={countsLoading ? '…' : totalCalls} sub="last 30 days, failed calls excluded" color="from-amber-500 to-amber-600" />
        <StatCard icon={DollarSignIcon} label="Total Cost" value={countsLoading ? '…' : fmtUsd(totalCost)} sub={countsLoading ? 'loading…' : `${totalTokens.toLocaleString()} tokens`} color="from-rose-500 to-rose-600" />
      </div>

      {modelsQuery.isLoading ? (
        <TabSkeleton />
      ) : modelList.length === 0 ? (
        <EmptyState
          icon={<CpuIcon size={26} />}
          title="No models loaded"
          description="Populate the catalog with the default LLM models to start routing calls."
          action={
            <button onClick={() => seedModels()} disabled={seeding} className="btn-primary flex items-center gap-2 mx-auto">
              {seeding ? (
                <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
              ) : (
                <DatabaseIcon size={15} />
              )}
              {seeding ? 'Seeding…' : 'Seed Models'}
            </button>
          }
        />
      ) : (
        <>
          <div className="flex justify-end">
            <button onClick={() => seedModels()} disabled={seeding} className="btn-secondary flex items-center gap-2 text-sm">
              {seeding ? <RefreshCwIcon size={14} className="animate-spin" /> : <DatabaseIcon size={14} />}
              Seed Models
            </button>
          </div>
          <div className="grid gap-2">
            {modelList.map((m) => (
              <div key={m.id} className="group rounded-2xl bg-gradient-to-b from-surface-800/50 to-surface-800/25 border border-surface-700/25 hover:border-surface-600/40 transition-all duration-200 p-4 flex flex-wrap items-center justify-between gap-4 min-w-0">
                <div className="flex items-center gap-4 min-w-0">
                  <ProviderAvatar provider={m.provider} color={providerColor(m.provider)} />
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <p className="font-medium text-sm text-surface-100 truncate">{m.model_name}</p>
                      <span className={cn('w-1.5 h-1.5 rounded-full flex-shrink-0', m.is_active ? 'bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.7)]' : 'bg-surface-600')} title={m.is_active ? 'Active' : 'Inactive'} />
                    </div>
                    <p className="text-xs text-surface-500 mt-0.5 truncate">{providerLabel(m.provider)}</p>
                  </div>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  <span className="px-2.5 py-1 rounded-lg bg-surface-900/60 border border-surface-700/30 text-[11px] font-mono text-surface-300">
                    <span className="text-surface-500">in </span>${m.input_price_per_1k}/1K
                  </span>
                  <span className="px-2.5 py-1 rounded-lg bg-surface-900/60 border border-surface-700/30 text-[11px] font-mono text-surface-300">
                    <span className="text-surface-500">out </span>${m.output_price_per_1k}/1K
                  </span>
                </div>
              </div>
            ))}
          </div>
        </>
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
