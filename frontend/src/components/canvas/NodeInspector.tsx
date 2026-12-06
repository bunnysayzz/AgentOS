import { useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { useCanvasStore } from '@/stores/canvas'
import type { NodeTypeEntry } from '@/types/canvas'
import { cn } from '@/utils/cn'

interface RefOption {
  id: string
  name: string
  hint?: string
}

interface McpServerRow {
  id: string
  name: string
  enabled?: boolean
  tools?: { name: string; description?: string }[] | null
}

/** Ref-id fields get a picker instead of a raw text box. */
const REF_PICKERS: Record<string, 'agent' | 'team' | 'tool' | 'prompt' | 'workflow' | 'orchestrator'> = {
  agent_id: 'agent',
  team_id: 'team',
  tool_id: 'tool',
  prompt_id: 'prompt',
  workflow_id: 'workflow',
  orchestrator_id: 'orchestrator',
}

function useRefOptions(wsId: string | undefined) {
  const agents = useQuery({
    queryKey: ['canvas-agents', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const teams = useQuery({
    queryKey: ['canvas-teams', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/teams`).then((r) => r.data),
    enabled: !!wsId,
  })
  const tools = useQuery({
    queryKey: ['canvas-tools', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/tools`).then((r) => r.data),
    enabled: !!wsId,
  })
  const mcpServers = useQuery({
    queryKey: ['canvas-mcp-servers', wsId],
    queryFn: () => api.get<McpServerRow[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: !!wsId,
  })
  const prompts = useQuery({
    queryKey: ['canvas-prompts', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: !!wsId,
  })
  const workflows = useQuery({
    queryKey: ['canvas-workflows', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/workflows/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const orchestrators = useQuery({
    queryKey: ['canvas-orchestrators', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/orchestrators`).then((r) => r.data),
    enabled: !!wsId,
  })

  return useMemo(() => {
    const list = (rows: unknown): RefOption[] =>
      Array.isArray(rows)
        ? rows.filter((r): r is { id: string; name: string } => !!r && typeof r.id === 'string' && typeof r.name === 'string')
        : []
    const toolOptions: RefOption[] = list(tools.data)
    for (const server of Array.isArray(mcpServers.data) ? mcpServers.data : []) {
      if (server.enabled === false) continue
      for (const t of server.tools || []) {
        if (!t?.name) continue
        toolOptions.push({ id: `mcp:${server.id}:${t.name}`, name: t.name, hint: server.name })
      }
    }
    return {
      agent: list(agents.data),
      team: list(teams.data),
      tool: toolOptions,
      prompt: list(prompts.data),
      workflow: list(workflows.data),
      orchestrator: list(orchestrators.data),
    } satisfies Record<string, RefOption[]>
  }, [agents.data, teams.data, tools.data, mcpServers.data, prompts.data, workflows.data, orchestrators.data])
}

function isComplexSchema(prop: Record<string, unknown>): boolean {
  const t = prop.type
  return t === 'object' || t === 'array' || (!t && typeof prop.properties === 'object')
}

/** One config field, rendered from the registry JSON Schema. */
function SchemaField({
  fieldKey,
  prop,
  value,
  onChange,
  options,
}: {
  fieldKey: string
  prop: Record<string, unknown>
  value: unknown
  onChange: (value: unknown) => void
  options: RefOption[]
}) {
  const label = fieldKey.replace(/_/g, ' ')
  const description = typeof prop.description === 'string' ? prop.description : ''
  const pickerKind = REF_PICKERS[fieldKey]

  if (pickerKind) {
    const current = typeof value === 'string' ? value : ''
    const found = options.some((o) => o.id === current)
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <select
          value={found ? current : ''}
          onChange={(e) => onChange(e.target.value || undefined)}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        >
          <option value="">Pick a {pickerKind}…</option>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.hint ? `${o.name} (${o.hint})` : o.name}
            </option>
          ))}
          {current && !found && <option value={current}>{current} (not found)</option>}
        </select>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (Array.isArray(prop.enum)) {
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <select
          value={typeof value === 'string' ? value : ''}
          onChange={(e) => onChange(e.target.value || undefined)}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        >
          <option value="">—</option>
          {(prop.enum as unknown[]).map((v) => (
            <option key={String(v)} value={String(v)}>
              {String(v)}
            </option>
          ))}
        </select>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (prop.type === 'boolean') {
    return (
      <label className="flex items-center gap-2 text-sm text-surface-300">
        <input
          type="checkbox"
          checked={value === true}
          onChange={(e) => onChange(e.target.checked || undefined)}
          className="accent-primary-500"
          data-testid={`inspector-field-${fieldKey}`}
        />
        <span className="capitalize">{label}</span>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (prop.type === 'integer' || prop.type === 'number') {
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <input
          type="number"
          value={typeof value === 'number' ? value : ''}
          onChange={(e) => {
            const v = e.target.value === '' ? undefined : Number(e.target.value)
            onChange(Number.isNaN(v as number) ? undefined : v)
          }}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        />
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (isComplexSchema(prop)) {
    return (
      <JsonField
        fieldKey={fieldKey}
        label={label}
        description={description}
        value={value}
        onChange={onChange}
      />
    )
  }

  return (
    <label className="block">
      <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
      <input
        type="text"
        value={typeof value === 'string' ? value : ''}
        onChange={(e) => onChange(e.target.value || undefined)}
        placeholder={description || label}
        className="input-field w-full mt-1 py-1.5 text-sm"
        data-testid={`inspector-field-${fieldKey}`}
      />
      {description && <span className="text-[11px] text-surface-500">{description}</span>}
    </label>
  )
}

function JsonField({
  fieldKey,
  label,
  description,
  value,
  onChange,
}: {
  fieldKey: string
  label: string
  description: string
  value: unknown
  onChange: (value: unknown) => void
}) {
  const [text, setText] = useState(() =>
    value === undefined ? '' : JSON.stringify(value, null, 2),
  )
  const [error, setError] = useState<string | null>(null)
  return (
    <label className="block">
      <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
      <textarea
        value={text}
        rows={3}
        onChange={(e) => {
          setText(e.target.value)
          if (e.target.value.trim() === '') {
            setError(null)
            onChange(undefined)
            return
          }
          try {
            onChange(JSON.parse(e.target.value))
            setError(null)
          } catch {
            setError('Not valid JSON yet')
          }
        }}
        placeholder="{}"
        className={cn('input-field w-full mt-1 py-1.5 text-sm font-mono', error && 'border-red-500/60')}
        data-testid={`inspector-field-${fieldKey}`}
      />
      {error ? (
        <span className="text-[11px] text-red-400">{error}</span>
      ) : (
        description && <span className="text-[11px] text-surface-500">{description}</span>
      )}
    </label>
  )
}

export interface WorkflowSummary {
  name: string
  status: string
  trigger_type?: string
  version?: number
}

/**
 * Right inspector: the selected node's fields, generated from the
 * registry config_schema, or the workflow settings when nothing is
 * selected.
 */
export default function NodeInspector({
  wsId,
  nodeTypes,
  workflow,
}: {
  wsId: string
  nodeTypes: NodeTypeEntry[]
  workflow: WorkflowSummary
}) {
  const selectedNodeId = useCanvasStore((s) => s.selectedNodeId)
  const nodes = useCanvasStore((s) => s.nodes)
  const updateNode = useCanvasStore((s) => s.updateNode)
  const options = useRefOptions(wsId)

  const node = nodes.find((n) => n.id === selectedNodeId)

  if (!node || node.id === 'trigger') {
    return (
      <div className="w-72 shrink-0 border-l border-surface-800 bg-surface-900/50 p-4 space-y-4 overflow-y-auto">
        <h3 className="font-medium text-sm">Workflow</h3>
        <div className="space-y-2 text-sm">
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Name</span>
            <span className="font-medium truncate">{workflow.name}</span>
          </div>
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Status</span>
            <span className="font-medium">{workflow.status}</span>
          </div>
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Trigger</span>
            <span className="font-medium">{workflow.trigger_type || 'manual'}</span>
          </div>
          {workflow.version != null && (
            <div className="flex justify-between gap-2">
              <span className="text-surface-500">Version</span>
              <span className="font-medium">v{workflow.version}</span>
            </div>
          )}
        </div>
        <p className="text-xs text-surface-500">
          Select a node on the canvas to edit it. Drag nodes from the palette, connect output dots to input dots.
        </p>
      </div>
    )
  }

  const entry = nodeTypes.find((t) => t.type === node.data.nodeType)
  const props = entry?.config_schema.properties || {}
  const errors = node.data.errors || []
  const config = node.data.config || {}

  const setField = (key: string, value: unknown) => {
    const next = { ...config }
    if (value === undefined) delete next[key]
    else next[key] = value
    updateNode(node.id, { config: next })
  }

  return (
    <div className="w-72 shrink-0 border-l border-surface-800 bg-surface-900/50 p-4 space-y-4 overflow-y-auto">
      <div>
        <p className="text-[10px] font-semibold uppercase tracking-wider text-surface-500">
          {entry?.label || node.data.nodeType}
        </p>
        <input
          type="text"
          value={node.data.name}
          onChange={(e) => updateNode(node.id, { name: e.target.value })}
          className="input-field w-full mt-1 py-1.5 text-sm font-medium"
          aria-label="Node name"
          data-testid="inspector-node-name"
        />
      </div>

      {errors.length > 0 && (
        <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2">
          {errors.map((e) => (
            <p key={e} className="text-xs text-red-300">
              {e}
            </p>
          ))}
        </div>
      )}

      {Object.keys(props).length === 0 && (
        <p className="text-xs text-surface-500">This node type has no configurable fields.</p>
      )}
      {Object.entries(props).map(([key, prop]) => (
        <SchemaField
          key={key}
          fieldKey={key}
          prop={prop as Record<string, unknown>}
          value={config[key]}
          onChange={(v) => setField(key, v)}
          options={options[REF_PICKERS[key]] || []}
        />
      ))}
    </div>
  )
}
