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
  /** Guest/viewer read-only canvas (#535): the footer must not tell
      them to click or drag to edit. Distinct from run-mode disabled,
      where the same user can edit again once the run ends. */
  readOnly?: boolean
  /** Below lg the palette floats over the canvas instead of sitting
      beside it (otherwise palette + inspector leave the canvas pane
      zero width). The parent toggles this; it only applies below lg. */
  overlayOpen?: boolean
  /** Close the overlay below lg. */
  onCloseOverlay?: () => void
  /** Node-types fetch state: loading and failure must not read as
      an empty registry (the signed-in empty-palette bug). */
  loading?: boolean
  error?: boolean
  onRetry?: () => void
}

/**
 * Left palette. Renders from GET /workflows/node-types, never from a
 * hardcoded list. Only node types the engine can run today are offered;
 * C4 types flip to available when their runners land. Click adds the
 * node at the canvas centre; drag it onto the canvas to place it.
 */
export default function Palette({ nodeTypes, onPick, disabled = false, readOnly = false, overlayOpen = true, onCloseOverlay, loading = false, error = false, onRetry }: PaletteProps) {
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
        // Labels stay readable at every width. The old lg to 1400px
        // icon rail hid every label and search box, so at a narrow
        // desktop width the palette was a strip of tiny unexplained
        // icons. The palette is narrower instead (224px, 288px on
        // wide screens) and labels wrap inside their button.
        'w-56 xl:w-72 shrink-0 border-r border-surface-600 bg-surface-900 flex flex-col min-h-0',
        // Below lg the palette is an overlay drawer over the canvas
        // pane, not a flex sibling: side by side it leaves the pane
        // zero width at 375/768px and under one node at 1024px. It
        // caps at 85vw so it never covers the whole screen.
        'max-lg:absolute max-lg:inset-y-0 max-lg:left-0 max-lg:z-30 max-lg:shadow-2xl max-lg:w-[min(18rem,85vw)]',
        !overlayOpen && 'max-lg:hidden',
        // Run mode: still readable, just not pickable. opacity-50
        // washed the labels out to pale grey.
        disabled && 'opacity-70 pointer-events-none',
      )}
      aria-disabled={disabled || undefined}
    >
      <div className="p-3 border-b border-surface-800">
        <div className="flex items-center gap-2">
          <div className="relative flex-1 min-w-0">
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
          {onCloseOverlay && (
            <button
              type="button"
              onClick={onCloseOverlay}
              className="lg:hidden text-surface-400 hover:text-white text-sm shrink-0 px-1"
              aria-label="Close node palette"
            >
              ✕
            </button>
          )}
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
        {loading && groups.length === 0 && (
          <div className="px-2 py-3 space-y-2" aria-busy="true" data-testid="palette-loading">
            <p className="text-sm text-surface-400">Loading node types…</p>
            <div className="h-9 rounded-lg bg-surface-800 animate-pulse" />
            <div className="h-9 rounded-lg bg-surface-800 animate-pulse" />
            <div className="h-9 rounded-lg bg-surface-800 animate-pulse" />
          </div>
        )}
        {error && groups.length === 0 && (
          <div className="px-2 py-3 space-y-2" data-testid="palette-error">
            <p className="text-sm text-red-400">Could not load node types.</p>
            <p className="text-xs text-surface-500">The palette is empty because the request failed, not because there are no nodes.</p>
            {onRetry && (
              <button type="button" onClick={onRetry} className="btn-secondary h-9 px-3 text-[13px]">
                Retry
              </button>
            )}
          </div>
        )}
        {!loading && !error && groups.length === 0 && (
          <p className="text-sm text-surface-500 px-2 py-3">
            {q ? 'No nodes match that search.' : 'No node types available yet.'}
          </p>
        )}
        {groups.map((group) => (
          <div key={group}>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-surface-400 px-2 mb-1.5">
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
                    title={t.label}
                    className={cn(
                      'w-full min-h-11 flex items-center gap-2.5 px-2.5 py-2 rounded-lg border border-transparent',
                      'text-left text-[13px] leading-snug text-surface-100 hover:bg-surface-800 hover:border-surface-700/50',
                      'cursor-grab active:cursor-grabbing transition-colors',
                    )}
                  >
                    <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-surface-800 text-primary-400">
                      <NodeCardIcon group={t.group} nodeType={t.type} />
                    </span>
                    <span className="min-w-0 break-words">{t.label}</span>
                  </button>
                ))}
            </div>
          </div>
        ))}
      </div>
      <p className="p-3 text-[11px] leading-relaxed text-surface-400 border-t border-surface-800" data-testid="palette-footer">
        {readOnly
          ? 'Read-only: you can look at every node, but only an editing role can change this workflow.'
          : 'Drag a node onto the canvas, or click to add it. Drag from an output dot to an input dot to connect.'}
      </p>
    </div>
  )
}
