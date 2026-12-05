import { ChevronDownIcon, ChevronUpIcon, PlusIcon, TrashIcon } from '@/components/Icons'

export type WorkflowStepType = 'agent' | 'tool' | 'prompt'

export interface WorkflowStep {
  id: string
  type: WorkflowStepType
  name: string
  config: string
}

const STEP_TYPES: { value: WorkflowStepType; label: string }[] = [
  { value: 'agent', label: 'Agent' },
  { value: 'tool', label: 'Tool' },
  { value: 'prompt', label: 'Prompt' },
]

export function newStep(index: number): WorkflowStep {
  return { id: `step-${index + 1}`, type: 'agent', name: '', config: '' }
}

/** Steps run in order: each step feeds the next. The DAG the API wants
 * is a linear chain of nodes with edges between consecutive steps. */
export function stepsToDag(steps: WorkflowStep[]): { nodes: Record<string, unknown>[]; edges: Record<string, string>[] } | null {
  const filled = steps.filter((s) => s.name.trim())
  if (filled.length === 0) return null
  const nodes = filled.map((s, i) => {
    const node: Record<string, unknown> = { id: s.id || `step-${i + 1}`, type: s.type, name: s.name.trim() }
    if (s.config.trim()) {
      try {
        node.config = JSON.parse(s.config)
      } catch {
        node.config = { raw: s.config.trim() }
      }
    }
    return node
  })
  const edges = nodes.slice(1).map((n, i) => ({ source: String(nodes[i].id), target: String(n.id) }))
  return { nodes, edges }
}

/** Read a DAG back into editor steps. Unknown node shapes degrade to a
 * named step with their extra fields kept as JSON config text. */
export function dagToSteps(dag: { nodes?: { id?: string; type?: string; name?: string; config?: unknown }[] } | null | undefined): WorkflowStep[] {
  if (!dag || !Array.isArray(dag.nodes) || dag.nodes.length === 0) return []
  return dag.nodes.map((n, i) => ({
    id: n.id || `step-${i + 1}`,
    type: (['agent', 'tool', 'prompt'].includes(n.type || '') ? n.type : 'agent') as WorkflowStepType,
    name: n.name || n.id || '',
    config: n.config ? JSON.stringify(n.config, null, 2) : '',
  }))
}

export default function WorkflowStepsEditor({ steps, onChange }: { steps: WorkflowStep[]; onChange: (steps: WorkflowStep[]) => void }) {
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

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-surface-300">Steps</p>
        <span className="text-xs text-surface-500">run in order, top to bottom</span>
      </div>
      {steps.length === 0 && (
        <p className="text-sm text-surface-500">No steps yet. A workflow with no steps can be saved and edited later.</p>
      )}
      {steps.map((step, i) => (
        <div key={step.id} className="rounded-xl border border-surface-700/40 bg-surface-800/50 p-3 space-y-2">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold text-surface-500 w-6 flex-shrink-0">{i + 1}.</span>
            <select
              value={step.type}
              onChange={(e) => update(i, { type: e.target.value as WorkflowStepType })}
              className="input-field w-28 py-1.5 text-sm"
              aria-label={`Step ${i + 1} type`}
            >
              {STEP_TYPES.map((t) => (
                <option key={t.value} value={t.value}>{t.label}</option>
              ))}
            </select>
            <input
              type="text"
              placeholder="Agent, tool or prompt name"
              value={step.name}
              onChange={(e) => update(i, { name: e.target.value })}
              className="input-field flex-1 py-1.5 text-sm"
              aria-label={`Step ${i + 1} name`}
            />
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
        </div>
      ))}
      <button type="button" onClick={add} className="btn-secondary flex items-center gap-2 text-sm">
        <PlusIcon size={14} />Add step
      </button>
    </div>
  )
}
