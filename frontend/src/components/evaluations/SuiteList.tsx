import { ListOrderedIcon, PlusIcon, RefreshCwIcon } from '@/components/Icons'
import EmptyState from '@/components/EmptyState'
import { cn } from '@/utils/cn'
import { fmtDate, type EvalSuite } from '@/components/evaluations/types'

interface SuiteListProps {
  suites: EvalSuite[]
  selectedSuiteId: string | null
  onSelect: (id: string) => void
  onRefresh: () => void
  onNewSuite: () => void
}

/** Left column: the suite list with its empty state. */
export default function SuiteList({ suites, selectedSuiteId, onSelect, onRefresh, onNewSuite }: SuiteListProps) {
  return (
    <div className="glass-panel p-5">
      <div className="flex items-center justify-between mb-3">
        <h3 className="font-medium flex items-center gap-2">
          <ListOrderedIcon size={16} className="text-primary-400" />
          Suites ({suites.length})
        </h3>
        <button
          onClick={onRefresh} aria-label="Refresh suites"
          className="p-1.5 rounded-lg text-surface-500 hover:text-surface-300 hover:bg-surface-800 transition-all"
        >
          <RefreshCwIcon size={14} />
        </button>
      </div>

      {suites.length === 0 ? (
        <EmptyState
          icon={<ListOrderedIcon size={24} />}
          title="No evaluation suites yet"
          description="A suite is a set of test cases with expected outputs. Create one, add cases, then run it against an agent to score quality before you ship changes."
          action={
            <button onClick={onNewSuite} className="btn-primary inline-flex items-center gap-2">
              <PlusIcon size={16} />New Suite
            </button>
          }
        />
      ) : (
        <div className="space-y-2 max-h-[420px] overflow-y-auto">
          {suites.map((suite) => (
            <div
              key={suite.id}
              onClick={() => onSelect(suite.id)}
              className={cn(
                'p-3 rounded-xl cursor-pointer transition-all border',
                selectedSuiteId === suite.id
                  ? 'bg-primary-500/10 border-primary-500/30'
                  : 'bg-surface-800/50 border-transparent hover:bg-surface-800',
              )}
            >
              <div className="flex items-center justify-between">
                <p className="text-sm font-medium text-surface-200">{suite.name}</p>
                <span className="chip text-[10px]">{suite.test_cases?.length || 0} cases</span>
              </div>
              {suite.description && (
                <p className="text-xs text-surface-500 mt-1 line-clamp-2">{suite.description}</p>
              )}
              <p className="text-[11px] text-surface-600 mt-1.5">{fmtDate(suite.created_at)}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
