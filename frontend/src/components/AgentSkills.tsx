import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { ScaleIcon, SparklesIcon, Trash2Icon } from '@/components/Icons'

export interface AgentSkill {
  id: string
  name: string
  description?: string | null
  model_provider?: string | null
  model_name?: string | null
  tool_ids?: string[]
  example_input?: string | null
  source_agent_name?: string | null
  created_at?: string | null
}

export interface ComparableAgent {
  id: string
  name: string
  system_prompt?: string | null
  model_provider?: string | null
  model_name?: string | null
  tool_ids?: string[]
  tool_names?: string[]
  config?: Record<string, unknown> | null
  version?: number
  config_history?: AgentConfigHistoryEntry[]
}

export interface AgentConfigHistoryEntry {
  version: number
  changed_fields: string[]
  recorded_at?: string
  snapshot: ComparableAgent
}

function configText(agent: ComparableAgent, path: string[]): string {
  let value: unknown = agent.config
  for (const key of path) {
    if (!value || typeof value !== 'object') return 'not set'
    value = (value as Record<string, unknown>)[key]
  }
  // Booleans read On/Off, and false equals unset (#458): knowledge
  // off and knowledge never configured are the same behaviour, so
  // the diff must not flag them as different.
  if (value === true) return 'On'
  if (value === false) return 'Off'
  if (value == null || value === '') {
    return path[path.length - 1].endsWith('_enabled') ? 'Off' : 'not set'
  }
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}

function toolsText(agent: ComparableAgent): string {
  // Names when the caller has them, a count otherwise. Raw tool
  // UUIDs tell the reader nothing (#458).
  const names = (agent.tool_names ?? []).filter(Boolean)
  if (names.length > 0) return names.join(', ')
  const count = (agent.tool_ids ?? []).length
  if (count === 0) return 'none'
  return `${count} tool${count === 1 ? '' : 's'}`
}

export function agentDiffRows(a: ComparableAgent, b: ComparableAgent) {
  const sameTools =
    [...(a.tool_ids ?? [])].sort().join(',') ===
    [...(b.tool_ids ?? [])].sort().join(',')
  const rows: { field: string; left: string; right: string; changed?: boolean }[] = [
    { field: 'System prompt', left: a.system_prompt || 'not set', right: b.system_prompt || 'not set' },
    { field: 'Provider', left: a.model_provider || 'not set', right: b.model_provider || 'not set' },
    { field: 'Model', left: a.model_name || 'not set', right: b.model_name || 'not set' },
    {
      field: 'Tools',
      left: toolsText(a),
      right: toolsText(b),
      // Display is count/names, but the diff still compares the
      // actual tool sets: swapping one tool for another counts.
      changed: !sameTools,
    },
    {
      field: 'Budget envelope',
      left: configText(a, ['budget_envelope']),
      right: configText(b, ['budget_envelope']),
    },
    {
      field: 'Approval mode',
      left: configText(a, ['guardrails', 'approval_mode']),
      right: configText(b, ['guardrails', 'approval_mode']),
    },
    {
      field: 'Output schema',
      left: configText(a, ['guardrails', 'output_schema']),
      right: configText(b, ['guardrails', 'output_schema']),
    },
    {
      field: 'Memory',
      left: configText(a, ['memory_mode']),
      right: configText(b, ['memory_mode']),
    },
    {
      field: 'Knowledge',
      left: configText(a, ['knowledge_enabled']),
      right: configText(b, ['knowledge_enabled']),
    },
  ]
  return rows.map((row) => ({
    ...row,
    changed: row.changed ?? row.left !== row.right,
  }))
}

/** Behaviour diff: two agents side by side, changed fields marked. */
export function AgentCompare({ agents }: { agents: ComparableAgent[] }) {
  const [leftId, setLeftId] = useState('')
  const [rightId, setRightId] = useState('')
  if (agents.length < 2) return null
  const left = agents.find((a) => a.id === leftId) ?? agents[0]
  const right = agents.find((a) => a.id === rightId) ?? agents[1]
  const rows = agentDiffRows(left, right)
  const changed = rows.filter((r) => r.changed).length
  return (
    <section className="glass-panel p-5 space-y-4" data-testid="agent-compare">
      <div>
        <h2 className="font-medium text-surface-100 flex items-center gap-2">
          <ScaleIcon size={16} className="text-primary-400" /> Compare agents
        </h2>
        <p className="text-sm text-surface-500 mt-1">
          Behaviour diff across prompt, model, tools, budget and approvals.
          {' '}{changed} of {rows.length} fields differ.
        </p>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="block text-xs text-surface-400">
          First agent
          <select
            className="select-field mt-1"
            value={left.id}
            onChange={(e) => setLeftId(e.target.value)}
            data-testid="compare-left"
          >
            {agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </label>
        <label className="block text-xs text-surface-400">
          Second agent
          <select
            className="select-field mt-1"
            value={right.id}
            onChange={(e) => setRightId(e.target.value)}
            data-testid="compare-right"
          >
            {agents.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
          </select>
        </label>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-surface-500">
              <th className="py-1.5 pr-3 font-medium">Field</th>
              <th className="py-1.5 pr-3 font-medium">{left.name}</th>
              <th className="py-1.5 font-medium">{right.name}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr
                key={row.field}
                className={`border-t border-surface-700/30 align-top ${row.changed ? 'bg-amber-500/5' : ''}`}
                data-changed={row.changed || undefined}
              >
                <td className="py-2 pr-3 text-surface-400 whitespace-nowrap">
                  {row.field}
                  {row.changed && <span className="chip text-[10px] ml-2 text-amber-400">differs</span>}
                </td>
                <td className="py-2 pr-3 text-surface-200 break-words max-w-[280px]">{row.left}</td>
                <td className="py-2 text-surface-200 break-words max-w-[280px]">{row.right}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}


/** Behaviour diff against stored version history: pick a previous
 * version, diff it against the current config field by field. */
export function AgentHistoryCompare({ agent }: { agent: ComparableAgent }) {
  const history = agent.config_history ?? []
  const [version, setVersion] = useState<number | null>(null)
  if (history.length === 0) {
    return (
      <section className="glass-panel p-5 space-y-2" data-testid="agent-history">
        <h3 className="font-medium">Version history</h3>
        <p className="text-sm text-surface-500">
          No previous versions stored yet. The next behaviour change
          (prompt, model, tools, config) freezes the current version
          here for comparison.
        </p>
      </section>
    )
  }
  const entry = history.find((h) => h.version === version) ?? history[history.length - 1]
  const rows = agentDiffRows(
    { ...entry.snapshot, id: agent.id, name: `v${entry.version}` },
    { ...agent, name: `v${agent.version ?? 'current'}` },
  )
  const changed = rows.filter((r) => r.changed).length
  return (
    <section className="glass-panel p-5 space-y-3" data-testid="agent-history">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h3 className="font-medium">Version history</h3>
        <label className="text-xs text-surface-400">
          Compare current against
          <select
            className="select-field ml-2 w-36"
            value={entry.version}
            onChange={(e) => setVersion(Number(e.target.value))}
            data-testid="history-version"
          >
            {history.map((h) => (
              <option key={h.version} value={h.version}>
                v{h.version}{h.recorded_at ? ` · ${h.recorded_at.slice(0, 10)}` : ''}
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="text-sm text-surface-500">
        v{entry.version} changed {entry.changed_fields.join(', ') || 'behaviour'}.
        {' '}{changed} of {rows.length} comparable fields differ from current.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-surface-500">
              <th className="py-1.5 pr-3 font-medium">Field</th>
              <th className="py-1.5 pr-3 font-medium">v{entry.version}</th>
              <th className="py-1.5 font-medium">Current</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.field} className={`border-t border-surface-700/30 align-top ${row.changed ? 'bg-amber-500/5' : ''}`} data-changed={row.changed || undefined}>
                <td className="py-2 pr-3 text-surface-400 whitespace-nowrap">
                  {row.field}
                  {row.changed && <span className="chip text-[10px] ml-2 text-amber-400">differs</span>}
                </td>
                <td className="py-2 pr-3 text-surface-200 break-words max-w-[280px]">{row.left}</td>
                <td className="py-2 text-surface-200 break-words max-w-[280px]">{row.right}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

/** Skills saved from successful runs, ready to turn back into agents. */
export default function AgentSkills({ wsId, isGuest }: { wsId: string; isGuest: boolean }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { data } = useQuery({
    queryKey: keys.skills(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/skills`).then((r) => r.data),
    enabled: !!wsId,
  })
  const skills: AgentSkill[] = Array.isArray(data) ? data : []

  const createAgent = useMutation({
    mutationFn: (skillId: string) =>
      api.post(`/workspaces/${wsId}/skills/${skillId}/create-agent`, {}).then((r) => r.data),
    onSuccess: (agent) => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      toast.success('Agent created from skill', `"${agent?.name || 'Agent'}" is ready.`)
      if (agent?.id) navigate(`/agents/${agent.id}`)
    },
    onError: (err: unknown) =>
      toast.error('Could not create agent from skill', apiErrorMessage(err)),
  })

  const deleteSkill = useMutation({
    mutationFn: (skillId: string) =>
      api.delete(`/workspaces/${wsId}/skills/${skillId}`).then((r) => r.data),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.skills(wsId) }),
    onError: (err: unknown) =>
      toast.error('Could not delete skill', apiErrorMessage(err)),
  })

  return (
    <section className="glass-panel p-5 space-y-4" data-testid="agent-skills">
      <div>
        <h2 className="font-medium text-surface-100 flex items-center gap-2">
          <SparklesIcon size={16} className="text-primary-400" /> Skills from successful runs
        </h2>
        <p className="text-sm text-surface-500 mt-1">
          Save a completed run as a skill in the Playground, then reuse its
          instructions, model and tools here. Secrets are never copied.
        </p>
      </div>
      {skills.length === 0 ? (
        <p className="text-sm text-surface-500" data-testid="skills-empty">
          No skills yet. Run an agent in the Playground and pick Save as skill.
        </p>
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2">
          {skills.map((skill) => (
            <li key={skill.id} className="rounded-xl border border-surface-700/30 bg-surface-900/40 p-4 space-y-2">
              <p className="font-medium text-surface-100 break-words">{skill.name}</p>
              {skill.description && (
                <p className="text-sm text-surface-500 break-words">{skill.description}</p>
              )}
              <p className="text-xs text-surface-500 break-words">
                {skill.model_name || 'model not recorded'}
                {skill.source_agent_name ? `, from ${skill.source_agent_name}` : ''}
                {` · ${(skill.tool_ids ?? []).length} tool${(skill.tool_ids ?? []).length === 1 ? '' : 's'}`}
              </p>
              {skill.example_input && (
                <p className="text-xs text-surface-400 break-words">
                  Worked on: {skill.example_input.slice(0, 160)}
                </p>
              )}
              {!isGuest && (
                <div className="flex items-center gap-2 pt-1">
                  <button
                    type="button"
                    className="btn-primary text-xs py-1.5 px-3 disabled:opacity-50"
                    disabled={createAgent.isPending}
                    onClick={() => createAgent.mutate(skill.id)}
                  >
                    Create agent
                  </button>
                  <button
                    type="button"
                    aria-label={`Delete skill ${skill.name}`}
                    title="Delete skill"
                    className="inline-flex h-8 w-8 items-center justify-center rounded-xl text-surface-500 hover:bg-red-500/10 hover:text-red-400"
                    onClick={() => confirm.danger(
                      'Delete skill?',
                      `Delete "${skill.name}"? Agents already created from it stay.`,
                      async () => { await deleteSkill.mutateAsync(skill.id) },
                      'Delete skill',
                    )}
                  >
                    <Trash2Icon size={14} />
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
