import { useMemo } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { motion } from 'framer-motion'
import {
  ActivityIcon, DollarSignIcon, MessageSquareIcon,
} from '@/components/Icons'
import api from '@/services/api'
import EmptyState from '@/components/EmptyState'
import { cn } from '@/utils/cn'
import { fmtUsd } from '@/components/mcp/mcpUi'
import { keys } from '@/api/keys'

interface Call { id: string; model_name: string; prompt_tokens: number; completion_tokens: number; cost_usd: number }

/** Lifetime spend and spend by model. Lives on the Telemetry page now
 * (costs are spend); moved out of the MCP page. */
export default function McpCosts() {
  const callsQuery = useQuery({
    queryKey: keys.mcpCalls,
    queryFn: () => api.get('/mcp/calls').then((r) => r.data),
  })

  const callList: Call[] = Array.isArray(callsQuery.data) ? callsQuery.data : []
  const totalTokens = callList.reduce((s, c) => s + (c.prompt_tokens || 0) + (c.completion_tokens || 0), 0)
  const totalCost = callList.reduce((s, c) => s + (c.cost_usd || 0), 0)

  const byModel = useMemo(() => {
    const map = new Map<string, { cost: number; tokens: number; calls: number }>()
    for (const c of callList) {
      const cur = map.get(c.model_name) || { cost: 0, tokens: 0, calls: 0 }
      cur.cost += c.cost_usd || 0
      cur.tokens += (c.prompt_tokens || 0) + (c.completion_tokens || 0)
      cur.calls += 1
      map.set(c.model_name, cur)
    }
    return [...map.entries()].sort((a, b) => b[1].cost - a[1].cost)
  }, [callList])

  return (
    <div className="grid gap-4">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <StatCard icon={DollarSignIcon} label="Lifetime Spend" value={fmtUsd(totalCost)} sub={`${callList.length} calls tracked`} color="from-emerald-500 to-emerald-600" />
        <StatCard icon={ActivityIcon} label="Tokens Processed" value={totalTokens.toLocaleString()} sub={`${byModel.length} model${byModel.length !== 1 ? 's' : ''} in use`} color="from-amber-500 to-amber-600" />
      </div>

      {callsQuery.isLoading ? (
        <TabSkeleton cards={2} />
      ) : byModel.length === 0 ? (
        <EmptyState
          icon={<DollarSignIcon size={26} />}
          title="No cost data yet"
          description="Cost data appears after you make LLM calls through the chat."
          action={
            <Link to="/playground" className="btn-primary flex items-center gap-2 mx-auto">
              <MessageSquareIcon size={15} />
              Start Chatting
            </Link>
          }
        />
      ) : (
        <div className="glass-panel p-5">
          <div className="flex items-center gap-2 mb-4">
            <DollarSignIcon size={15} className="text-primary-400" />
            <h3 className="font-medium text-sm text-surface-100">Spend by model</h3>
            <span className="h-px flex-1 bg-white/[0.06]" />
          </div>
          <div className="space-y-4">
            {byModel.map(([name, stat]) => {
              const pct = totalCost > 0 ? (stat.cost / totalCost) * 100 : 0
              return (
                <div key={name}>
                  <div className="flex items-center justify-between mb-1.5 gap-3">
                    <p className="text-sm text-surface-200 truncate font-medium">{name}</p>
                    <div className="flex items-center gap-3 flex-shrink-0 text-xs">
                      <span className="text-surface-500">{stat.calls} call{stat.calls !== 1 ? 's' : ''} · {stat.tokens.toLocaleString()} tok</span>
                      <span className="font-mono text-surface-200">{fmtUsd(stat.cost)}</span>
                      <span className="w-10 text-right text-surface-500 font-mono">{pct.toFixed(0)}%</span>
                    </div>
                  </div>
                  <div className="h-1.5 rounded-full bg-surface-800/80 overflow-hidden">
                    <motion.div
                      className="h-full rounded-full bg-gradient-to-r from-primary-500 to-primary-400"
                      initial={{ width: 0 }}
                      animate={{ width: `${Math.max(pct, 1)}%` }}
                      transition={{ duration: 0.5, ease: [0.22, 1, 0.36, 1] }}
                    />
                  </div>
                </div>
              )
            })}
          </div>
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
