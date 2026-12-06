import { useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { ChevronDownIcon, ChevronUpIcon, PlusIcon, TrashIcon } from '@/components/Icons'

export type WorkflowStepType = 'agent' | 'tool' | 'prompt'

export type WorkflowStepOnError = 'stop' | 'continue' | 'continue_with_default'

export interface WorkflowStep {
  id: string
  type: WorkflowStepType
  name: string
  config: string
  /** Id of the picked agent/tool/prompt. The run resolves by this id,
   * so a rename never breaks the step and nobody has to type (or paste)
   * a name to use a tool in a workflow. */
  refId?: string
  /** Extra attempts after the first try (0 to 4). Saved as
   * config.retry.max_attempts. */
  retries?: number
  /** What the run does when this step still fails after its retries.
   * Saved as config.on_error. */
  onError?: WorkflowStepOnError
}

const STEP_TYPES: { value: WorkflowStepType; label: string }[] = [
  { value: 'agent', label: 'Agent' },
  { value: 'tool', label: 'Tool' },
  { value: 'prompt', label: 'Prompt' },
]

/** The config key the backend binds by id for each step type. */
const REF_ID_KEY: Record<WorkflowStepType, string> = {
  agent: 'agent_id',
  tool: 'tool_id',
  prompt: 'prompt_id',
}

export function newStep(index: number): WorkflowStep {
  return { id: `step-${index + 1}`, type: 'agent', name: '', config: '' }
}

interface PickerOption {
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

function useStepOptions(wsId: string | undefined) {
  const agents = useQuery({
    queryKey: ['workflow-agents', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const tools = useQuery({
    queryKey: ['workflow-tools', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/tools`).then((r) => r.data),
    enabled: !!wsId,
  })
  const mcpServers = useQuery({
    queryKey: ['workflow-mcp-servers', wsId],
    queryFn: () => api.get<McpServerRow[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: !!wsId,
  })
  const prompts = useQuery({
    queryKey: ['workflow-prompts', wsId],
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: !!wsId,
  })

  return useMemo(() => {
    const list = (rows: unknown): { id: string; name: string }[] =>
      Array.isArray(rows) ? rows.filter((r): r is { id: string; name: string } => !!r && typeof r.id === 'string' && typeof r.name === 'string') : []
    const toolOptions: PickerOption[] = list(tools.data).map((t) => ({ id: t.id, name: t.name }))
    // MCP server tools live in the same registry the run resolves from,
    // under synthetic ids (mcp:server:name), so they are pickable here
    // exactly like registered tools.
    for (const server of Array.isArray(mcpServers.data) ? mcpServers.data : []) {
      if (server.enabled === false) continue
      for (const t of server.tools || []) {
        if (!t?.name) continue
        toolOptions.push({ id: `mcp:${server.id}:${t.name}`, name: t.name, hint: server.name })
      }
    }
    const options: Record<WorkflowStepType, PickerOption[]> = {
      agent: list(agents.data).map((a) => ({ id: a.id, name: a.name })),
      tool: toolOptions,
      prompt: list(prompts.data).map((p) => ({ id: p.id, name: p.name })),
    }
    return options
  }, [agents.data, tools.data, mcpServers.data, prompts.data])
}

/** Steps run in order: each step feeds the next. The DAG the API wants
 * is a linear chain of nodes with edges between consecutive steps.
 * A picked step binds by id in the node config; the name stays as the
 * display label and the fallback if no id is bound. */
export function stepsToDag(steps: WorkflowStep[]): { nodes: Record<string, unknown>[]; edges: Record<string, string>[] } | null {
  const filled = steps.filter((s) => s.name.trim())
  if (filled.length === 0) return null
  const nodes = filled.map((s, i) => {
    const node: Record<string, unknown> = { id: s.id || `step-${i + 1}`, type: s.type, name: s.name.trim() }
    let cfg: Record<string, unknown> = {}
    if (s.config.trim()) {
      try {
        const parsed = JSON.parse(s.config)
        cfg = parsed && typeof parsed === 'object' ? parsed : { raw: s.config.trim() }
      } catch {
        cfg = { raw: s.config.trim() }
      }
    }
    if (s.refId) cfg[REF_ID_KEY[s.type]] = s.refId
    if (typeof s.retries === 'number' && s.retries > 0) {
      cfg.retry = { max_attempts: Math.min(5, s.retries + 1) }
    }
    if (s.onError && s.onError !== 'stop') cfg.on_error = s.onError
    if (Object.keys(cfg).length > 0) node.config = cfg
    return node
  })
  const edges = nodes.slice(1).map((n, i) => ({ source: String(nodes[i].id), target: String(n.id) }))
  return { nodes, edges }
}

/** Read a DAG back into editor steps. Unknown node shapes degrade to a
 * named step with their extra fields kept as JSON config text. The id
 * binding comes back out of the config so it is never shown as text. */
export function dagToSteps(dag: { nodes?: { id?: string; type?: string; name?: string; config?: unknown }[] } | null | undefined): WorkflowStep[] {
  if (!dag || !Array.isArray(dag.nodes) || dag.nodes.length === 0) return []
  return dag.nodes.map((n, i) => {
    const type = (['agent', 'tool', 'prompt'].includes(n.type || '') ? n.type : 'agent') as WorkflowStepType
    let refId: string | undefined
    let config = ''
    let retries: number | undefined
    let onError: WorkflowStepOnError | undefined
    if (n.config && typeof n.config === 'object' && !Array.isArray(n.config)) {
      const cfg = { ...(n.config as Record<string, unknown>) }
      const idKey = REF_ID_KEY[type]
      if (typeof cfg[idKey] === 'string') refId = cfg[idKey] as string
      delete cfg.agent_id
      delete cfg.tool_id
      delete cfg.prompt_id
      const retry = cfg.retry as { max_attempts?: unknown } | undefined
      if (retry && typeof retry === 'object' && typeof retry.max_attempts === 'number' && retry.max_attempts > 1) {
        retries = Math.min(4, retry.max_attempts - 1)
      }
      delete cfg.retry
      if (cfg.on_error === 'continue' || cfg.on_error === 'continue_with_default') {
        onError = cfg.on_error
      }
      delete cfg.on_error
      if (Object.keys(cfg).length > 0) config = JSON.stringify(cfg, null, 2)
    } else if (typeof n.config === 'string') {
      config = n.config
    } else if (n.config) {
      config = JSON.stringify(n.config, null, 2)
    }
    return {
      id: n.id || `step-${i + 1}`,
      type,
      name: n.name || n.id || '',
      config,
      ...(refId ? { refId } : {}),
      ...(typeof retries === 'number' ? { retries } : {}),
      ...(onError ? { onError } : {}),
    }
  })
}

/**
 * The steps list. In read-only mode (the canvas is the editor since C2)
 * it renders a static list with no controls; editing happens on the
 * Canvas tab.
 */
export default function WorkflowStepsEditor({ steps, onChange, wsId, readOnly }: { steps: WorkflowStep[]; onChange: (steps: WorkflowStep[]) => void; wsId?: string; readOnly?: boolean }) {
  const options = useStepOptions(wsId)
  if (readOnly) {
    return (
      <div className="space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-sm font-medium text-surface-300">Steps</p>
          <span className="text-xs text-surface-500">run in order, top to bottom</span>
        </div>
        {steps.length === 0 && (
          <p className="text-sm text-surface-500">No steps yet. Use the Canvas tab to build this workflow.</p>
        )}
        <ol className="space-y-2">
          {steps.map((step, i) => (
            <li key={step.id} className="flex items-center gap-3 py-2 px-3 rounded-xl bg-surface-800/50">
              <span className="text-xs font-semibold text-surface-500 w-5 flex-shrink-0">{i + 1}.</span>
              <span className="text-[10px] font-semibold uppercase px-2 py-0.5 rounded-full border border-surface-600/50 text-surface-400 flex-shrink-0">{step.type}</span>
              <span className="text-sm font-medium truncate">{step.name || step.id}</span>
              {step.config.trim() && (
                <span className="text-xs text-surface-500 font-mono truncate hidden sm:inline">{step.config.trim().slice(0, 80)}</span>
              )}
            </li>
          ))}
        </ol>
      </div>
    )
  }
  const update = (i: number, patch: Partial<WorkflowStep>) => {
    const next = steps.map((s, j) => (j === i ? { ...s, ...patch } : s))
    onChange(next)
  }
  const move = (i: number, dir: -1 | 1) => {
    const j = i + dir
    if (j < 0 || j >= steps.length) return
    const next = [...steps]
    const [s] = next.splice(i, 1)
    next.splice(j, 0, s)
    onChange(next)
  }
  const remove = (i: number) => onChange(steps.filter((_, j) => j !== i))
  const add = () => onChange([...steps, newStep(steps.length)])

  /** Picking a step binds it by id. A step whose name is not in the
   * list (typed before pickers existed, or the item was deleted) is
   * kept as a legacy option so saving never silently drops it. */
  const pick = (i: number, value: string) => {
    const step = steps[i]
    if (!step || value === '__legacy__') return
    if (!value) {
      update(i, { name: '', refId: undefined })
      return
    }
    const found = options[step.type].find((o) => o.id === value)
    if (found) update(i, { name: found.name, refId: found.id })
  }

  const selectValue = (step: WorkflowStep): string => {
    if (step.refId && options[step.type].some((o) => o.id === step.refId)) return step.refId
    const byName = options[step.type].find((o) => o.name === step.name)
    if (byName) return byName.id
    if (step.name.trim()) return '__legacy__'
    return ''
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-surface-300">Steps</p>
        <span className="text-xs text-surface-500">run in order, top to bottom</span>
      </div>
      {steps.length === 0 && (
        <p className="text-sm text-surface-500">No steps yet. A workflow with no steps can be saved and edited later.</p>
      )}
      {steps.map((step, i) => {
        const opts = options[step.type]
        const value = selectValue(step)
        const legacy = value === '__legacy__'
        return (
        <div key={step.id} className="rounded-xl border border-surface-700/40 bg-surface-800/50 p-3 space-y-2">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold text-surface-500 w-6 flex-shrink-0">{i + 1}.</span>
            <select
              value={step.type}
              onChange={(e) => update(i, { type: e.target.value as WorkflowStepType, name: '', refId: undefined })}
              className="input-field w-28 py-1.5 text-sm"
              aria-label={`Step ${i + 1} type`}
            >
              {STEP_TYPES.map((t) => (
                <option key={t.value} value={t.value}>{t.label}</option>
              ))}
            </select>
            {wsId ? (
              <select
                value={value}
                onChange={(e) => pick(i, e.target.value)}
                className="input-field flex-1 py-1.5 text-sm"
                aria-label={`Step ${i + 1} ${step.type}`}
              >
                <option value="">Pick a {step.type}…</option>
                {opts.map((o) => (
                  <option key={o.id} value={o.id}>{o.hint ? `${o.name} (${o.hint})` : o.name}</option>
                ))}
                {legacy && <option value="__legacy__">{step.name} (not found)</option>}
              </select>
            ) : (
              <input
                type="text"
                placeholder="Agent, tool or prompt name"
                value={step.name}
                onChange={(e) => update(i, { name: e.target.value })}
                className="input-field flex-1 py-1.5 text-sm"
                aria-label={`Step ${i + 1} name`}
              />
            )}
            <button type="button" onClick={() => move(i, -1)} disabled={i === 0} className="p-1.5 rounded-lg text-surface-500 hover:text-surface-300 disabled:opacity-30" title="Move up">
              <ChevronUpIcon size={14} />
            </button>
            <button type="button" onClick={() => move(i, 1)} disabled={i === steps.length - 1} className="p-1.5 rounded-lg text-surface-500 hover:text-surface-300 disabled:opacity-30" title="Move down">
              <ChevronDownIcon size={14} />
            </button>
            <button type="button" onClick={() => remove(i)} className="p-1.5 rounded-lg text-surface-500 hover:text-red-400" title="Remove step">
              <TrashIcon size={14} />
            </button>
          </div>
          <input
            type="text"
            placeholder='Config (optional JSON, e.g. {"model": "gpt-4o"})'
            value={step.config}
            onChange={(e) => update(i, { config: e.target.value })}
            className="input-field py-1.5 text-sm font-mono"
            aria-label={`Step ${i + 1} config`}
          />
          <div className="flex items-center gap-4">
            <label className="flex items-center gap-1.5 text-xs text-surface-400">
              Retries
              <input
                type="number"
                min={0}
                max={4}
                value={step.retries ?? 0}
                onChange={(e) => {
                  const v = Math.max(0, Math.min(4, Number(e.target.value) || 0))
                  update(i, { retries: v === 0 ? undefined : v })
                }}
                className="input-field w-16 py-1 text-sm"
                aria-label={`Step ${i + 1} retries`}
              />
            </label>
            <label className="flex items-center gap-1.5 text-xs text-surface-400">
              On error
              <select
                value={step.onError ?? 'stop'}
                onChange={(e) => update(i, { onError: e.target.value === 'stop' ? undefined : (e.target.value as WorkflowStepOnError) })}
                className="input-field py-1 text-sm"
                aria-label={`Step ${i + 1} on error`}
              >
                <option value="stop">Stop the run</option>
                <option value="continue">Continue with error</option>
                <option value="continue_with_default">Continue with default output</option>
              </select>
            </label>
          </div>
        </div>
        )
      })}
      <button type="button" onClick={add} className="btn-secondary flex items-center gap-2 text-sm">
        <PlusIcon size={14} />Add step
      </button>
    </div>
  )
}
