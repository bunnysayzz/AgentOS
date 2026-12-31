import { formatDurationMs } from '@/utils/duration'
import { motion } from 'framer-motion'
import { ActivityIcon, ClockIcon, DollarSignIcon, GitBranchIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'
import type { ExecNode, ExecutionGraph } from '@/types/api'
import { formatCostUsd } from '../utils/cost'

/**
 * The read-only execution graph - summary cards + node timeline table.
 * Extracted from ExecutionGraphs.tsx so the Workflows execution view renders
 * the exact same graph instead of its own duplicated timeline.
 */

function Th({ children, className }: { children?: React.ReactNode; className?: string }) {
  return <th className={cn('px-4 py-3 text-left text-[10px] font-mono uppercase tracking-wider text-surface-500 font-medium whitespace-nowrap', className)}>{children}</th>
}

function Td({ children, className }: { children?: React.ReactNode; className?: string }) {
  return <td className={cn('px-4 py-3 text-sm whitespace-nowrap', className)}>{children}</td>
}

export function statusBadgeClass(s: string) {
  return cn(
    'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border',
    s === 'completed'
      ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
      : s === 'failed'
        ? 'text-red-400 bg-red-500/10 border-red-500/20'
        : s === 'running'
          ? 'text-sky-400 bg-sky-500/10 border-sky-500/20'
          : 'text-surface-400 bg-surface-800 border-surface-700/30',
  )
}

const staggerContainer = {
  hidden: {},
  show: { transition: { staggerChildren: 0.04, delayChildren: 0.05 } },
}
const staggerRow = {
  hidden: { opacity: 0, x: -8 },
  show: { opacity: 1, x: 0, transition: { duration: 0.3, ease: [0.22, 1, 0.36, 1] as const } },
}

export default function ExecutionGraphView({ graph }: { graph: ExecutionGraph }) {
  const nodes: ExecNode[] = graph?.nodes || []
  return (
    <>
      {/* Summary */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="card"><GitBranchIcon size={18} className="text-primary-400 mb-2" /><p className="text-2xl font-bold">{nodes.length}</p><p className="text-xs text-surface-500">Nodes</p></div>
        <div className="card"><ActivityIcon size={18} className={cn('mb-2', graph.total_duration_ms > 0 ? 'text-emerald-400' : 'text-surface-500')} /><p className="text-2xl font-bold">{formatDurationMs(graph.total_duration_ms)}</p><p className="text-xs text-surface-500">Total Duration</p></div>
        <div className="card"><DollarSignIcon size={18} className={cn('mb-2', graph.total_cost_usd > 0 ? 'text-emerald-400' : 'text-surface-500')} /><p className="text-2xl font-bold">{formatCostUsd(graph.total_cost_usd, '$0.00')}</p><p className="text-xs text-surface-500">Total Cost</p></div>
        <div className="card"><ClockIcon size={18} className={cn('mb-2', graph.total_tokens > 0 ? 'text-amber-400' : 'text-surface-500')} /><p className="text-2xl font-bold">{graph.total_tokens?.toLocaleString() || '0'}</p><p className="text-xs text-surface-500">Total Tokens</p></div>
      </div>

      {/* Nodes - data table */}
      <div className="glass-panel overflow-hidden">
        <div className="px-5 pt-5 pb-3">
          <h3 className="font-medium">Node Timeline</h3>
          <p className="text-xs text-surface-500 mt-0.5">{nodes.length} {nodes.length === 1 ? 'node' : 'nodes'} traced for this execution. Agent and team runs show one node per run, with that run's tokens and cost.</p>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px]">
            <thead>
              <tr className="border-b border-white/[0.06] bg-white/[0.02]">
                <Th>#</Th>
                <Th>Node</Th>
                <Th>Type</Th>
                <Th>Status</Th>
                <Th className="text-right">Duration</Th>
                <Th className="text-right">Cost</Th>
                <Th className="text-right">Tokens</Th>
              </tr>
            </thead>
            <motion.tbody
              className="divide-y divide-white/[0.04]"
              variants={staggerContainer}
              initial="hidden"
              animate="show"
            >
              {nodes.map((n, i) => (
                <motion.tr key={n.id} variants={staggerRow} className="group hover:bg-white/[0.03] transition-colors duration-100">
                  <Td className="text-surface-600 font-mono text-xs">{i + 1}</Td>
                  <Td className="max-w-[240px]">
                    <span className="font-medium text-surface-200 truncate block" title={n.node_name || n.node_type}>{n.node_name || n.node_type}</span>
                    {n.error_message && <span className="block text-[11px] text-red-400 truncate mt-0.5" title={n.error_message}>{n.error_message}</span>}
                  </Td>
                  <Td><span className="chip text-[10px]">{n.node_type}</span></Td>
                  <Td><span className={statusBadgeClass(n.status)}>{n.status}</span></Td>
                  <Td className="text-right text-surface-400 tabular-nums">{formatDurationMs(n.duration_ms)}</Td>
                  <Td className="text-right text-surface-400 tabular-nums">{n.cost_usd != null ? `${formatCostUsd(n.cost_usd)}` : '-'}</Td>
                  <Td className="text-right text-surface-400 tabular-nums">
                    {(n.prompt_tokens || n.completion_tokens) ? ((n.prompt_tokens || 0) + (n.completion_tokens || 0)).toLocaleString() : '-'}
                  </Td>
                </motion.tr>
              ))}
            </motion.tbody>
          </table>
        </div>
      </div>
    </>
  )
}
