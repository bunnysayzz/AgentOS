import { memo } from 'react'
import { Handle, Position, useStore, type NodeProps } from '@xyflow/react'
import {
  ActivityIcon, ArchiveIcon, BotIcon, ClockIcon, CodeIcon, CopyIcon, DatabaseIcon, FileTextIcon,
  GitBranchIcon, GlobeIcon, LayersIcon, LinkIcon, MessageSquareIcon, RefreshCwIcon,
  RouteIcon, SendIcon, ShieldCheckIcon, ShieldIcon, TrashIcon, UsersIcon,
  WorkflowIcon, WrenchIcon, ZapIcon,
} from '@/components/Icons'
import { GROUP_BORDER, TRIGGER_NODE_ID, type CanvasNodeData } from '@/types/canvas'
import { normalizeSwitchCases } from '@/utils/switchCases'
import { useCanvasStore } from '@/stores/canvas'
import { cn } from '@/utils/cn'
import { formatCostUsd } from '../../utils/cost'

function GroupIcon({ group, nodeType }: { group: string | null; nodeType: string }) {
  const size = 18
  const byType: Record<string, React.ReactNode> = {
    condition: <GitBranchIcon size={size} />,
    switch: <RouteIcon size={size} />,
    merge: <LayersIcon size={size} />,
    loop: <RefreshCwIcon size={size} />,
    agent: <BotIcon size={size} />,
    team: <UsersIcon size={size} />,
    http: <GlobeIcon size={size} />,
    webhook: <LinkIcon size={size} />,
    code: <CodeIcon size={size} />,
    delay: <ClockIcon size={size} />,
    approval: <ShieldCheckIcon size={size} />,
    message: <MessageSquareIcon size={size} />,
    trigger: <ZapIcon size={size} />,
    prompt: <FileTextIcon size={size} />,
    tool: <WrenchIcon size={size} />,
    transform: <ActivityIcon size={size} />,
    orchestrator: <RouteIcon size={size} />,
    sub_workflow: <WorkflowIcon size={size} />,
    wait: <ClockIcon size={size} />,
    deliver: <SendIcon size={size} />,
    artifact: <ArchiveIcon size={size} />,
    guardrail: <ShieldCheckIcon size={size} />,
  }
  if (byType[nodeType]) return <>{byType[nodeType]}</>
  switch (group) {
    case 'Agents':
      return <BotIcon size={size} />
    case 'Logic':
      return <GitBranchIcon size={size} />
    case 'Data':
      return <DatabaseIcon size={size} />
    case 'Delivery':
      return <SendIcon size={size} />
    case 'Control':
      return <ShieldIcon size={size} />
    default:
      return <WorkflowIcon size={size} />
  }
}

function NodeCardInner({ id, data, selected }: NodeProps) {
  const setPendingConnectionFrom = useCanvasStore((s) => s.setPendingConnectionFrom)
  const removeNode = useCanvasStore((s) => s.removeNode)
  const duplicateNode = useCanvasStore((s) => s.duplicateNode)
  const selectNode = useCanvasStore((s) => s.selectNode)
  const setSelectedSubSlot = useCanvasStore((s) => s.setSelectedSubSlot)
  // Level of detail: zoomed out past 0.5 the node body is unreadable
  // anyway, so the detail rows (status, run line, sub-slots) drop out
  // and only the name + handles render. Selective subscription: only
  // the zoom value re-renders the node, pans do not.
  const zoom = useStore((s) => s.transform[2])
  const showDetail = zoom >= 0.5
  const d = data as unknown as CanvasNodeData & { readOnly?: boolean }
  const readOnly = d.readOnly === true
  const errors = d.errors || []
  const hasError = errors.length > 0
  // Non-blocking warnings (e.g. disconnected): amber dot, shown only
  // when the node has no hard error.
  const warnings = d.warnings || []
  const hasWarning = !hasError && warnings.length > 0
  const isCondition = d.nodeType === 'condition'
  const isAgent = d.nodeType === 'agent'
  const isSwitch = d.nodeType === 'switch'
  const cfg = (d.config || {}) as Record<string, unknown>
  const switchHandles: string[] = isSwitch
    ? [
        ...normalizeSwitchCases(cfg.cases)
          .map((c) => String(c?.label || ''))
          .filter(Boolean),
        'default',
      ]
    : []
  const border = GROUP_BORDER[d.group || ''] || 'border-l-surface-600'
  const status = hasError ? errors[0] : configuredSummary(d)
  // The bound ref's name reads the wiring off the canvas: "Agent ·
  // Web Researcher" instead of the bare "Agent · agent bound". The
  // summary stays as the fallback until the name resolves (or when
  // nothing is bound yet).
  const detail = d.boundName ? `${d.label} · ${d.boundName}` : `${d.label} · ${status}`
  const subSlots = isAgent ? agentSubSlots(cfg) : null
  // V-P2-1: disabled, unconfigured, and stale nodes must read
  // differently at a glance. Unconfigured = the summary says nothing
  // is bound yet; stale = a non-blocking warning (disconnected, stale
  // ref) sits on the node. Disabled is its own data field.
  const isUnconfigured =
    !hasError && (status === 'unconfigured' || status.startsWith('no '))
  const isStale = hasWarning
  // Handle labels (condition true/false, switch cases) drop out below
  // 0.7x zoom, where 10px text renders unreadable (V-P2-6). The
  // handles themselves stay: they are the connect targets.
  const showHandleLabels = zoom >= 0.7
  // C7 live run state: status ring, active-node pulse, per-node
  // tokens/cost, failed-node error. Set by the canvas page from the
  // polled execution; absent when no run is watched.
  const run = d.run
  const runRing =
    run?.status === 'running'
      ? 'ring-2 ring-amber-400 animate-pulse'
      : run?.status === 'completed'
        ? 'ring-2 ring-emerald-500/70'
        : run?.status === 'failed'
          ? 'ring-2 ring-red-500'
          : run?.status === 'skipped'
            ? 'ring-1 ring-surface-600 opacity-70'
            : ''

  return (
    <div className="flex flex-col items-center">
    <div
      className={cn(
        'group relative w-[240px] rounded-xl border border-surface-600 bg-surface-900 shadow-lg',
        'border-l-4',
        border,
        selected && 'ring-2 ring-primary-400',
        hasError && 'border-red-500/60',
        // V-P2-1: unconfigured nodes fade, disabled nodes get a dashed
        // border plus muted, stale (warning) nodes a yellow left edge.
        isUnconfigured && 'opacity-80',
        d.disabled && 'border-dashed opacity-70',
        isStale && 'border-l-amber-400',
        runRing,
      )}
      data-testid={`canvas-node-${id}`}
      data-run-status={run?.status || undefined}
      // Detail hides below 0.5x zoom (#550 fit can go to 0.15x);
      // the hover title keeps the bound agent/tool readable there.
      title={showDetail ? undefined : detail}
      // V-P1-3: a switch card grows with its case count so the output
      // handles sit a fixed 28px apart instead of crowding on a
      // percentage spread across a fixed 59px card. (handles + 1) rows
      // of 28px: 4 handles -> 140px, 6 handles -> 196px, inside the
      // 200px switch row pitch.
      style={isSwitch ? { minHeight: `${(switchHandles.length + 1) * 28}px` } : undefined}
    >
      <Handle
        type="target"
        position={Position.Left}
        id="in"
        data-testid={`target-${id}`}
        title="Drop a connection here"
        className="!w-4 !h-4 !bg-surface-400 !border-surface-900 cursor-crosshair hover:!bg-primary-300"
      />
      <div className="flex items-center gap-2 px-3 pt-2.5">
        <span className="text-primary-400 shrink-0">
          <GroupIcon group={d.group} nodeType={d.nodeType} />
        </span>
        <span className="text-sm font-medium truncate" title={d.name}>
          {d.name}
        </span>
        {hasError && (
          <span
            className="ml-auto shrink-0 w-4 h-4 rounded-full bg-red-500 text-white text-[10px] leading-4 text-center font-bold"
            title={errors.join('; ')}
            data-testid={`node-error-${id}`}
          >
            !
          </span>
        )}
        {hasWarning && (
          <span
            className="ml-auto shrink-0 w-4 h-4 rounded-full bg-amber-500 text-white text-[10px] leading-4 text-center font-bold"
            title={warnings.join('; ')}
            data-testid={`node-warning-${id}`}
          >
            !
          </span>
        )}
      </div>
      <div className="px-3 pb-2.5 pt-0.5">
        {showDetail && (
          <p className="text-xs text-surface-400 truncate" title={detail}>
            {detail}
          </p>
        )}
        {/* Run status renders at every zoom (#550): fit can land
            below 0.5x on a wide graph, and a failed node must still
            say so there, not only via the ring. */}
        {run && (
          <p
            className="text-[11px] truncate mt-0.5"
            data-testid={`node-run-${id}`}
            title={run.error || undefined}
          >
            <span
              className={
                run.status === 'failed'
                  ? 'canvas-label-red'
                  : run.status === 'running'
                    ? 'canvas-label-amber'
                    : run.status === 'completed'
                      ? 'canvas-label-emerald'
                      : 'text-surface-500'
              }
            >
              {run.status === 'failed' ? `Failed: ${run.error || 'error'}` : run.status}
            </span>
            {(run.tokens != null || run.cost != null) && (
              <span className="text-surface-400">
                {' '}
                · {run.tokens != null ? `${run.tokens} tok` : ''}
                {run.tokens != null && run.cost != null ? ' · ' : ''}
                {run.cost != null ? `${formatCostUsd(Number(run.cost))}` : ''}
              </span>
            )}
          </p>
        )}
      </div>
      {/* Output handles. Condition nodes get one per case, labelled.
          Switch nodes get one per case label plus default. */}
      {isCondition ? (
        <>
          <Handle
            type="source"
            position={Position.Right}
            id="true"
            data-testid={`source-${id}-true`}
            style={{ top: '32%' }}
            title="Drag from here to connect"
            className="!w-4 !h-4 !bg-emerald-400 !border-surface-900 cursor-crosshair hover:!bg-emerald-300"
          />
          <Handle
            type="source"
            position={Position.Right}
            id="false"
            data-testid={`source-${id}-false`}
            style={{ top: '68%' }}
            title="Drag from here to connect"
            className="!w-4 !h-4 !bg-red-400 !border-surface-900 cursor-crosshair hover:!bg-red-300"
          />
          {/* V-P2-3: labels sit on their handles (same top percent,
              vertically centered), not 4px off. V-P2-6: hidden below
              0.7x zoom. */}
          {showHandleLabels && (
            <>
              <span className="absolute -right-9 top-[32%] -translate-y-1/2 text-[10px] font-semibold canvas-label-emerald pointer-events-none">true</span>
              <span className="absolute -right-9 top-[68%] -translate-y-1/2 text-[10px] font-semibold canvas-label-red pointer-events-none">false</span>
            </>
          )}
        </>
      ) : isSwitch ? (
        <>
          {switchHandles.map((label, i) => (
            <span key={label}>
              <Handle
                type="source"
                position={Position.Right}
                id={label}
                data-testid={`source-${id}-${label}`}
                style={{ top: `${((i + 1) * 100) / (switchHandles.length + 1)}%` }}
                title="Drag from here to connect"
                className="!w-4 !h-4 !bg-amber-400 !border-surface-900 cursor-crosshair hover:!bg-amber-300"
              />
              {/* V-P0-2: labels stay inside the node bounds. The column
                  gap is 80px and the label starts 36px past the node
                  edge, so it is capped at 40px with truncation and the
                  full label on hover. V-P2-6: hidden below 0.7x zoom. */}
              {showHandleLabels && (
                <span
                  className="absolute -right-9 max-w-[40px] truncate text-[10px] font-semibold canvas-label-amber pointer-events-none"
                  style={{ top: `calc(${((i + 1) * 100) / (switchHandles.length + 1)}% - 6px)` }}
                  title={label}
                >
                  {label}
                </span>
              )}
            </span>
          ))}
        </>
      ) : (
        <Handle
          type="source"
          position={Position.Right}
          id="out"
          data-testid={`source-${id}`}
          title="Drag from here to connect"
          className="!w-4 !h-4 !bg-surface-400 !border-surface-900 cursor-crosshair hover:!bg-primary-300"
        />
      )}
      {/* `+` stub: pick the next node, auto-wired from this one. Shown
          on hover and on selected nodes: hover does not exist on touch
          (V-P2-9), but tapping a node selects it. It sits inside the
          node bounds (bottom-right corner), not sticking out past the
          right edge: out there the inspector overlay covers it on a
          chain that reaches the right edge of the canvas. */}
      {!readOnly && (
      <button
        type="button"
        aria-label={`Add node after ${d.name}`}
        data-testid={`add-after-${id}`}
        onClick={(e) => {
          e.stopPropagation()
          setPendingConnectionFrom(id)
        }}
        className={cn(
          'absolute right-2 top-[calc(100%-8px)] -translate-y-1/2 w-6 h-6 rounded-full border border-surface-600 bg-surface-800 text-surface-300 hover:text-white hover:border-primary-400 hover:bg-primary-500/20 text-sm leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity',
          selected && 'opacity-100',
        )}
      >
        +
      </button>
      )}
      {/* Hover duplicate (C8); copy/paste is Ctrl+C / Ctrl+V and the toolbar. */}
      {!readOnly && (
      <button
        type="button"
        aria-label={`Duplicate ${d.name}`}
        data-testid={`duplicate-${id}`}
        title="Duplicate (Ctrl+D)"
        onClick={(e) => {
          e.stopPropagation()
          duplicateNode(id)
        }}
        className={cn(
          'absolute -top-2 right-4 w-7 h-7 rounded-full bg-surface-700 text-surface-200 text-xs leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity hover:bg-surface-600',
          selected && 'opacity-100',
        )}
      >
        <CopyIcon size={11} className="mx-auto" />
      </button>
      )}
      {/* Hover delete. */}
      {!readOnly && (
      <button
        type="button"
        aria-label={`Delete ${d.name}`}
        data-testid={`delete-${id}`}
        onClick={(e) => {
          e.stopPropagation()
          removeNode(id)
        }}
        className={cn(
          'absolute -top-2 -right-2 w-7 h-7 rounded-full bg-red-500/90 text-white text-xs leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity',
          selected && 'opacity-100',
        )}
      >
        <TrashIcon size={11} className="mx-auto" />
      </button>
      )}
    </div>
    {/* C3: agent sub-node slots, attached below the node with dashed
        connectors, like n8n. Config slots, not graph nodes: clicking
        one opens its section in the inspector. */}
    {showDetail && subSlots && (
      <div
        className={cn(
          'flex flex-col items-center',
          isUnconfigured && 'opacity-80',
          d.disabled && 'opacity-70',
        )}
        data-testid={`subslots-${id}`}
      >
        <div className="h-2 border-l border-dashed border-surface-500" aria-hidden />
        {subSlots.map((slot, i) => (
          <div key={slot.key} className="flex flex-col items-center">
            {i > 0 && <div className="h-1 border-l border-dashed border-surface-500" aria-hidden />}
            <button
              type="button"
              aria-label={`${slot.label} for ${d.name}`}
              data-testid={`subslot-${slot.key}-${id}`}
              title={slot.title || slot.value}
              onClick={(e) => {
                e.stopPropagation()
                selectNode(id)
                setSelectedSubSlot(slot.key)
              }}
              className="flex items-center gap-1.5 rounded-full border border-dashed border-surface-500 bg-surface-800/80 px-2.5 py-0.5 text-[11px] text-surface-300 hover:border-primary-400 hover:text-white"
            >
              <span className="font-medium text-surface-400">{slot.label}</span>
              <span className="truncate max-w-[150px]">{slot.value}</span>
            </button>
          </div>
        ))}
      </div>
    )}
    </div>
  )
}

/** Sub-slot summaries for an agent node: model, memory, tools. */
function agentSubSlots(cfg: Record<string, unknown>): { key: 'model' | 'memory' | 'tools'; label: string; value: string; title?: string }[] {
  const override = (cfg.model_override || {}) as Record<string, unknown>
  const memory = (cfg.memory || {}) as Record<string, unknown>
  const toolIds = cfg.tool_ids
  // V-P2-2: the pill truncates at 150px, and "provider / model" cut
  // off the model, the part that matters. Show the model name in
  // full and keep the provider in the tooltip.
  const fullModel =
    override.provider || override.model
      ? `${String(override.provider || '')}${override.provider && override.model ? ' / ' : ''}${String(override.model || '')}`.trim() || 'set'
      : 'agent default'
  const modelValue = override.model
    ? String(override.model)
    : override.provider
      ? String(override.provider)
      : 'agent default'
  const memoryValue = memory.mode ? String(memory.mode) : 'agent default'
  const toolsValue = Array.isArray(toolIds)
    ? toolIds.length === 0
      ? 'none'
      : `${toolIds.length} selected`
    : 'agent default'
  return [
    { key: 'model', label: 'Model', value: modelValue, title: fullModel },
    { key: 'memory', label: 'Memory', value: memoryValue },
    { key: 'tools', label: 'Tools', value: toolsValue },
  ]
}

/** One-line config summary: what the node is set to, or what is missing. */
function configuredSummary(d: CanvasNodeData): string {
  const cfg = d.config || {}
  switch (d.nodeType) {
    case 'agent':
    case 'agent_call':
      return cfg.agent_deleted
        ? 'agent deleted - rebind'
        : cfg.agent_id
          ? 'agent bound'
          : 'no agent bound'
    case 'team':
      return cfg.team_id ? 'team bound' : 'no team bound'
    case 'tool':
      return cfg.tool_id ? 'tool bound' : 'no tool bound'
    case 'prompt':
      return cfg.prompt_id || cfg.prompt ? 'prompt bound' : 'no prompt bound'
    case 'sub_workflow':
      return cfg.workflow_id ? 'workflow bound' : 'no workflow bound'
    case 'condition':
      return cfg.expression ? 'expression set' : 'no expression'
    case 'loop':
      return cfg.items ? 'items set' : 'no items'
    case 'orchestrator':
      return cfg.orchestrator_id ? 'orchestrator bound' : 'no orchestrator bound'
    case 'switch': {
      const labels = normalizeSwitchCases(cfg.cases).map((c) => String(c?.label || '')).filter(Boolean)
      return labels.length > 0 ? `cases: ${labels.join(', ')}` : 'no cases'
    }
    case 'merge':
      return `mode: ${String(cfg.mode || 'append')}${cfg.wait_for_all === false ? ', first branch wins' : ''}`
    case 'transform': {
      const raw = cfg.fields
      const keys = Array.isArray(raw)
        ? raw.map((f) => String((f as { key?: string })?.key || '')).filter(Boolean)
        : raw && typeof raw === 'object'
          ? Object.keys(raw as Record<string, unknown>)
          : []
      return keys.length > 0 ? `sets ${keys.join(', ')}` : 'no fields'
    }
    case 'wait':
      return cfg.seconds ? `wait ${String(cfg.seconds)}s` : cfg.until ? `wait until ${String(cfg.until)}` : 'no wait set'
    case 'deliver':
      return cfg.channel ? `channel: ${String(cfg.channel)}` : 'no channel'
    case 'artifact':
      return cfg.name ? `saves ${String(cfg.name)}` : 'no name'
    case 'guardrail': {
      const caps: string[] = []
      if (cfg.max_cost_usd != null) caps.push(`$${String(cfg.max_cost_usd)} cap`)
      if (cfg.max_tokens != null) caps.push(`${String(cfg.max_tokens)} tokens`)
      if (cfg.block_on_pii) caps.push('blocks PII')
      return caps.length > 0 ? caps.join(', ') : 'no caps set'
    }
    default:
      return Object.keys(cfg).length > 0 ? 'configured' : 'unconfigured'
  }
}

export const NodeCard = memo(NodeCardInner)

/** The trigger: a pennant/flag shape with a lightning badge, no input port. */
export function TriggerNode({ data }: NodeProps) {
  const d = data as unknown as CanvasNodeData & { readOnly?: boolean }
  const readOnly = d.readOnly === true
  return (
    <div
      className="relative w-[240px] rounded-xl border border-amber-500/50 bg-amber-500/10 shadow-lg px-3 py-2.5"
      data-testid="canvas-node-trigger"
    >
      <div className="flex items-center gap-2">
        <span className="w-6 h-6 rounded-full bg-amber-500 text-surface-950 flex items-center justify-center shrink-0">
          <ZapIcon size={13} />
        </span>
        <span className="text-sm font-medium truncate">{d.name}</span>
      </div>
      {/* V-P2-4: one trigger line only, the name above. The old
          "{triggerType} trigger" line inside the card repeated the
          name, and the floating "Trigger" caption below the node hung
          across whatever node was dragged underneath it. Both are
          gone. */}
      <Handle
        type="source"
        position={Position.Right}
        id="out"
        data-testid="source-trigger"
        title="Drag from here to connect"
        className="!w-4 !h-4 !bg-amber-400 !border-surface-900 cursor-crosshair hover:!bg-amber-300"
      />
      {!readOnly && (
      <button
        type="button"
        aria-label="Add node after trigger"
        data-testid={`add-after-${TRIGGER_NODE_ID}`}
        onClick={(e) => {
          e.stopPropagation()
          useCanvasStore.getState().setPendingConnectionFrom(TRIGGER_NODE_ID)
        }}
        className="absolute right-2 top-[calc(100%-8px)] -translate-y-1/2 w-6 h-6 rounded-full border border-surface-600 bg-surface-800 text-surface-300 hover:text-white hover:border-primary-400 hover:bg-primary-500/20 text-sm leading-none"
      >
        +
      </button>
      )}
    </div>
  )
}

export function NodeCardIcon({ group, nodeType }: { group: string | null; nodeType: string }) {
  return <GroupIcon group={group} nodeType={nodeType} />
}
