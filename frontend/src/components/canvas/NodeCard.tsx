import { memo } from 'react'
import { Handle, Position, useStore, type NodeProps } from '@xyflow/react'
import {
  BotIcon, CopyIcon, DatabaseIcon, GitBranchIcon, SendIcon, ShieldIcon,
  TrashIcon, WorkflowIcon, ZapIcon,
} from '@/components/Icons'
import { GROUP_BORDER, TRIGGER_NODE_ID, type CanvasNodeData } from '@/types/canvas'
import { normalizeSwitchCases } from '@/utils/switchCases'
import { useCanvasStore } from '@/stores/canvas'
import { cn } from '@/utils/cn'

function GroupIcon({ group, nodeType }: { group: string | null; nodeType: string }) {
  const size = 16
  if (nodeType === 'condition' || nodeType === 'switch' || nodeType === 'merge' || nodeType === 'loop') {
    return <GitBranchIcon size={size} />
  }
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
  const d = data as unknown as CanvasNodeData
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
  const subSlots = isAgent ? agentSubSlots(cfg) : null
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
        'group relative w-[220px] rounded-xl border border-surface-700/60 bg-surface-900 shadow-lg',
        'border-l-4',
        border,
        selected && 'ring-2 ring-primary-400',
        hasError && 'border-red-500/60',
        runRing,
      )}
      data-testid={`canvas-node-${id}`}
      data-run-status={run?.status || undefined}
    >
      <Handle
        type="target"
        position={Position.Left}
        id="in"
        data-testid={`target-${id}`}
        className="!w-3 !h-3 !bg-surface-400 !border-surface-900"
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
          <p className="text-[11px] text-surface-500 truncate" title={status}>
            {d.label} · {status}
          </p>
        )}
        {showDetail && run && (
          <p
            className="text-[11px] truncate mt-0.5"
            data-testid={`node-run-${id}`}
            title={run.error || undefined}
          >
            <span
              className={
                run.status === 'failed'
                  ? 'text-red-400'
                  : run.status === 'running'
                    ? 'text-amber-400'
                    : run.status === 'completed'
                      ? 'text-emerald-400'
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
                {run.cost != null ? `$${Number(run.cost).toFixed(4)}` : ''}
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
            className="!w-3 !h-3 !bg-emerald-400 !border-surface-900"
          />
          <Handle
            type="source"
            position={Position.Right}
            id="false"
            data-testid={`source-${id}-false`}
            style={{ top: '68%' }}
            className="!w-3 !h-3 !bg-red-400 !border-surface-900"
          />
          <span className="absolute -right-9 top-[26%] text-[10px] font-semibold text-emerald-400 pointer-events-none">true</span>
          <span className="absolute -right-9 top-[62%] text-[10px] font-semibold text-red-400 pointer-events-none">false</span>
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
                className="!w-3 !h-3 !bg-amber-400 !border-surface-900"
              />
              <span
                className="absolute -right-9 text-[10px] font-semibold text-amber-400 pointer-events-none"
                style={{ top: `calc(${((i + 1) * 100) / (switchHandles.length + 1)}% - 6px)` }}
              >
                {label}
              </span>
            </span>
          ))}
        </>
      ) : (
        <Handle
          type="source"
          position={Position.Right}
          id="out"
          data-testid={`source-${id}`}
          className="!w-3 !h-3 !bg-surface-400 !border-surface-900"
        />
      )}
      {/* `+` stub: pick the next node, auto-wired from this one. */}
      <button
        type="button"
        aria-label={`Add node after ${d.name}`}
        data-testid={`add-after-${id}`}
        onClick={(e) => {
          e.stopPropagation()
          setPendingConnectionFrom(id)
        }}
        className="absolute -right-3 top-[calc(100%-8px)] -translate-y-1/2 w-6 h-6 rounded-full border border-surface-600 bg-surface-800 text-surface-300 hover:text-white hover:border-primary-400 hover:bg-primary-500/20 text-sm leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
      >
        +
      </button>
      {/* Hover duplicate (C8); copy/paste is Ctrl+C / Ctrl+V and the toolbar. */}
      <button
        type="button"
        aria-label={`Duplicate ${d.name}`}
        data-testid={`duplicate-${id}`}
        title="Duplicate (Ctrl+D)"
        onClick={(e) => {
          e.stopPropagation()
          duplicateNode(id)
        }}
        className="absolute -top-2 right-4 w-5 h-5 rounded-full bg-surface-700 text-surface-200 text-xs leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity hover:bg-surface-600"
      >
        <CopyIcon size={11} className="mx-auto" />
      </button>
      {/* Hover delete. */}
      <button
        type="button"
        aria-label={`Delete ${d.name}`}
        data-testid={`delete-${id}`}
        onClick={(e) => {
          e.stopPropagation()
          removeNode(id)
        }}
        className="absolute -top-2 -right-2 w-5 h-5 rounded-full bg-red-500/90 text-white text-xs leading-none opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
      >
        <TrashIcon size={11} className="mx-auto" />
      </button>
    </div>
    {/* C3: agent sub-node slots, attached below the node with dashed
        connectors, like n8n. Config slots, not graph nodes: clicking
        one opens its section in the inspector. */}
    {showDetail && subSlots && (
      <div className="flex flex-col items-center" data-testid={`subslots-${id}`}>
        <div className="h-2 border-l border-dashed border-surface-500" aria-hidden />
        {subSlots.map((slot, i) => (
          <div key={slot.key} className="flex flex-col items-center">
            {i > 0 && <div className="h-1 border-l border-dashed border-surface-500" aria-hidden />}
            <button
              type="button"
              aria-label={`${slot.label} for ${d.name}`}
              data-testid={`subslot-${slot.key}-${id}`}
              title={slot.value}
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
    <span className="text-center text-[11px] text-surface-500 pointer-events-none mt-1">
      {d.name}
    </span>
    </div>
  )
}

/** Sub-slot summaries for an agent node: model, memory, tools. */
function agentSubSlots(cfg: Record<string, unknown>): { key: 'model' | 'memory' | 'tools'; label: string; value: string }[] {
  const override = (cfg.model_override || {}) as Record<string, unknown>
  const memory = (cfg.memory || {}) as Record<string, unknown>
  const toolIds = cfg.tool_ids
  const modelValue =
    override.provider || override.model
      ? `${String(override.provider || '')}${override.provider && override.model ? ' / ' : ''}${String(override.model || '')}`.trim() || 'set'
      : 'agent default'
  const memoryValue = memory.mode ? String(memory.mode) : 'agent default'
  const toolsValue = Array.isArray(toolIds)
    ? toolIds.length === 0
      ? 'none'
      : `${toolIds.length} selected`
    : 'agent default'
  return [
    { key: 'model', label: 'Model', value: modelValue },
    { key: 'memory', label: 'Memory', value: memoryValue },
    { key: 'tools', label: 'Tools', value: toolsValue },
  ]
}

/** One-line config summary: what the node is set to, or what is missing. */
function configuredSummary(d: CanvasNodeData): string {
  const cfg = d.config || {}
  switch (d.nodeType) {
    case 'agent':
      return cfg.agent_id ? 'agent bound' : 'no agent bound'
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
      const fields = (cfg.fields as { key?: string }[] | undefined) || []
      return fields.length > 0
        ? `sets ${fields.map((f) => String(f?.key || '')).filter(Boolean).join(', ')}`
        : 'no fields'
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
  const d = data as unknown as CanvasNodeData
  const triggerType = d.triggerType || 'manual'
  return (
    <div
      className="relative w-[180px] rounded-xl border border-amber-500/50 bg-amber-500/10 shadow-lg px-3 py-2.5"
      data-testid="canvas-node-trigger"
    >
      <div className="flex items-center gap-2">
        <span className="w-6 h-6 rounded-full bg-amber-500 text-surface-950 flex items-center justify-center shrink-0">
          <ZapIcon size={13} />
        </span>
        <span className="text-sm font-medium truncate">{d.name}</span>
      </div>
      <p className="text-[11px] text-amber-400/80 mt-1 capitalize">{triggerType} trigger</p>
      <Handle
        type="source"
        position={Position.Right}
        id="out"
        data-testid="source-trigger"
        className="!w-3 !h-3 !bg-amber-400 !border-surface-900"
      />
      <button
        type="button"
        aria-label="Add node after trigger"
        data-testid={`add-after-${TRIGGER_NODE_ID}`}
        onClick={(e) => {
          e.stopPropagation()
          useCanvasStore.getState().setPendingConnectionFrom(TRIGGER_NODE_ID)
        }}
        className="absolute -right-3 top-[calc(100%-8px)] -translate-y-1/2 w-6 h-6 rounded-full border border-surface-600 bg-surface-800 text-surface-300 hover:text-white hover:border-primary-400 hover:bg-primary-500/20 text-sm leading-none"
      >
        +
      </button>
      <span className="absolute -bottom-5 left-0 right-0 text-center text-[11px] text-surface-500 pointer-events-none">
        Trigger
      </span>
    </div>
  )
}

export function NodeCardIcon({ group, nodeType }: { group: string | null; nodeType: string }) {
  return <GroupIcon group={group} nodeType={nodeType} />
}
