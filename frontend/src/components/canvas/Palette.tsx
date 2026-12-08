import { useDeferredValue, useState } from 'react'
import { SearchIcon } from '@/components/Icons'
import { GROUP_ORDER, type NodeTypeEntry } from '@/types/canvas'
import { useCanvasStore } from '@/stores/canvas'
import { NodeCardIcon } from './NodeCard'
import { cn } from '@/utils/cn'

interface PaletteProps {
  nodeTypes: NodeTypeEntry[]
  /** Called when the user picks a type (click, or drop on the canvas). */
  onPick: (type: string) => void
  /** Run mode: palette stays mounted (so the canvas pane never shifts
      width) but nothing in it can be picked or dragged. */
  disabled?: boolean
}

/**
 * Left palette. Renders from GET /workflows/node-types, never from a
 * hardcoded list. Only node types the engine can run today are offered;
 * C4 types flip to available when their runners land. Click adds the
 * node at the canvas centre; drag it onto the canvas to place it.
 */
export default function Palette({ nodeTypes, onPick, disabled = false }: PaletteProps) {
  const [query, setQuery] = useState('')
  // Typing stays urgent, filtering is deferred: the input never lags
  // behind keystrokes while the list re-filters.
  const deferredQuery = useDeferredValue(query)
  const pendingConnectionFrom = useCanvasStore((s) => s.pendingConnectionFrom)
  const setPendingConnectionFrom = useCanvasStore((s) => s.setPendingConnectionFrom)

  const available = nodeTypes.filter((t) => t.available && t.group)
  const q = deferredQuery.trim().toLowerCase()
  const filtered = q
    ? available.filter((t) => t.label.toLowerCase().includes(q) || t.type.includes(q))
    : available
  const groups = GROUP_ORDER.filter((g) => g !== 'Trigger' && filtered.some((t) => t.group === g))

  const dragStart = (e: React.DragEvent, type: string) => {
    e.dataTransfer.setData('application/agentos-node-type', type)
    e.dataTransfer.effectAllowed = 'move'
  }

  return (
    <div
      className={cn(
        'w-60 shrink-0 border-r border-surface-800 bg-surface-900/50 flex flex-col min-h-0',
        disabled && 'opacity-50 pointer-events-none',
      )}
      aria-disabled={disabled || undefined}
    >
      <div className="p-3 border-b border-surface-800">
        <div className="relative">
          <SearchIcon size={14} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-surface-500" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search nodes…"
            aria-label="Search nodes"
            disabled={disabled}
            className="input-field w-full pl-8 py-1.5 text-sm"
          />
        </div>
        {pendingConnectionFrom && (
          <div className="mt-2 flex items-center justify-between gap-2 rounded-lg bg-primary-500/10 border border-primary-500/30 px-2.5 py-1.5">
            <p className="text-[11px] text-primary-300">Pick a node to connect after the selected one</p>
            <button
              type="button"
              onClick={() => setPendingConnectionFrom(null)}
              className="text-xs text-surface-400 hover:text-white shrink-0"
              aria-label="Cancel connecting"
            >
              ✕
            </button>
          </div>
        )}
      </div>
      <div className="flex-1 overflow-y-auto p-2 space-y-4">
        {groups.length === 0 && (
          <p className="text-sm text-surface-500 px-2 py-3">
            {q ? 'No nodes match that search.' : 'No node types available yet.'}
          </p>
        )}
        {groups.map((group) => (
          <div key={group}>
            <p className="text-[10px] font-semibold uppercase tracking-wider text-surface-500 px-2 mb-1.5">
              {group}
            </p>
            <div className="space-y-1">
              {filtered
                .filter((t) => t.group === group)
                .map((t) => (
                  <button
                    key={t.type}
                    type="button"
                    draggable={!disabled}
                    onDragStart={(e) => dragStart(e, t.type)}
                    onClick={() => onPick(t.type)}
                    disabled={disabled}
                    data-testid={`palette-node-${t.type}`}
                    className={cn(
                      'w-full flex items-center gap-2 px-2.5 py-2 rounded-lg border border-transparent',
                      'text-left text-sm text-surface-200 hover:bg-surface-800 hover:border-surface-700/50',
                      'cursor-grab active:cursor-grabbing transition-colors',
                    )}
                  >
                    <span className="text-primary-400 shrink-0">
                      <NodeCardIcon group={t.group} nodeType={t.type} />
                    </span>
                    <span className="truncate">{t.label}</span>
                  </button>
                ))}
            </div>
          </div>
        ))}
      </div>
      <p className="p-3 text-[11px] text-surface-500 border-t border-surface-800">
        Drag a node onto the canvas, or click to add it. Drag from an output dot to an input dot to connect.
      </p>
    </div>
  )
}
