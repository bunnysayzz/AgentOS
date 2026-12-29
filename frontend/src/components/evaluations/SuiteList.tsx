import { plural } from '@/utils/plural'
import { ListOrderedIcon, PlusIcon, RefreshCwIcon, Trash2Icon } from '@/components/Icons'
import EmptyState from '@/components/EmptyState'
import { cn } from '@/utils/cn'
import { fmtDate, type EvalSuite } from '@/components/evaluations/types'

interface SuiteListProps {
  suites: EvalSuite[]
  selectedSuiteId: string | null
  onSelect: (id: string) => void
  onRefresh: () => void
  /** Absent for guests (#446): no New Suite button in the empty state. */
  onNewSuite?: () => void
  /** Admin-only suite delete (#438); absent hides the control. */
  onDeleteSuite?: (suite: EvalSuite) => void
}

/** Left column: the suite list with its empty state. */
export default function SuiteList({ suites, selectedSuiteId, onSelect, onRefresh, onNewSuite, onDeleteSuite }: SuiteListProps) {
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
            onNewSuite ? (
              <button onClick={onNewSuite} className="btn-primary inline-flex items-center gap-2">
                <PlusIcon size={16} />New Suite
              </button>
            ) : undefined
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
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-medium text-surface-200 min-w-0 truncate">{suite.name}</p>
                <span className="flex items-center gap-1.5 shrink-0">
                  <span className="chip text-[10px]">{plural(suite.test_cases?.length || 0, 'case')}</span>
                  {onDeleteSuite && (
                    <button
                      type="button"
                      aria-label={`Delete suite ${suite.name}`}
                      title="Delete suite and its runs"
                      onClick={(e) => { e.stopPropagation(); onDeleteSuite(suite) }}
                      className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                    >
                      <Trash2Icon size={14} />
                    </button>
                  )}
                </span>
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
