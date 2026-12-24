import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { DatabaseIcon, PlusIcon, Trash2Icon } from '@/components/Icons'

export interface StateVariable {
  key: string
  type: string
}

export const STATE_VARIABLE_TYPES = [
  'string', 'number', 'boolean', 'object', 'array', 'json',
] as const

/** Typed workflow state variables (dag_definition.state_keys).
 * Transform nodes write them as {{state.key}}; a write that does
 * not match the declared type fails the node with a clear error
 * instead of poisoning downstream nodes. */
export default function StateVariables({
  wsId,
  workflow,
  compact = false,
  readOnly = false,
}: {
  wsId: string
  compact?: boolean
  /** Guest/viewer: show the declared variables, offer no edits.
      Saving PATCHes the workflow, which only 401/403s for them. */
  readOnly?: boolean
  workflow: {
    id: string
    dag_definition?: {
      state_keys?: StateVariable[]
      [key: string]: unknown
    } | null
  }
}) {
  const qc = useQueryClient()
  const declared = workflow.dag_definition?.state_keys ?? []
  const [rows, setRows] = useState<StateVariable[]>(declared)
  const [error, setError] = useState('')

  useEffect(() => {
    setRows(workflow.dag_definition?.state_keys ?? [])
  }, [workflow.id, JSON.stringify(workflow.dag_definition?.state_keys ?? [])])

  const save = useMutation({
    mutationFn: (stateKeys: StateVariable[]) =>
      api.patch(`/workspaces/${wsId}/workflows/${workflow.id}`, {
        dag_definition: {
          ...(workflow.dag_definition ?? {}),
          state_keys: stateKeys,
        },
      }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('State variables saved', 'Typed state is live for the next run.')
    },
    onError: (err: unknown) =>
      setError(apiErrorMessage(err, 'Could not save state variables.')),
  })

  const submit = () => {
    if (readOnly) return
    const cleaned = rows
      .map((r) => ({ key: r.key.trim(), type: r.type }))
      .filter((r) => r.key)
    const seen = new Set<string>()
    for (const row of cleaned) {
      if (seen.has(row.key)) {
        setError(`Duplicate state variable: ${row.key}`)
        return
      }
      seen.add(row.key)
    }
    setError('')
    save.mutate(cleaned)
  }

  return (
    <section className={compact ? "glass-panel p-4 space-y-3 max-h-[45dvh] overflow-y-auto" : "glass-panel p-5 space-y-4"} data-testid="state-variables">
      <div>
        <h3 className="font-medium text-surface-100 flex items-center gap-2">
          <DatabaseIcon size={16} className="text-primary-400" /> State variables
        </h3>
        <p className="text-sm text-surface-500 mt-1">
          Declare typed flow state. Transform nodes write it and later nodes
          read it as {'{{state.key}}'}. A value that does not match the
          declared type fails the node with a clear error. JSON means a
          structured object or array.
        </p>
      </div>

      {rows.length === 0 && (
        <p className="text-sm text-surface-500">No state variables declared yet.</p>
      )}
      {readOnly && (
        <p className="text-sm text-surface-500">Read-only. Sign in with an editing role to change state variables.</p>
      )}
      <ul className="space-y-2">
        {rows.map((row, i) => (
          <li key={i} className="flex flex-wrap items-center gap-2">
            <input
              disabled={readOnly}
              aria-label={`State variable ${i + 1} name`}
              className="input-field flex-1 min-w-[160px] font-mono text-sm"
              placeholder="stage"
              value={row.key}
              onChange={(e) =>
                setRows(rows.map((r, j) => (j === i ? { ...r, key: e.target.value } : r)))
              }
            />
            <select
              disabled={readOnly}
              aria-label={`State variable ${i + 1} type`}
              className="select-field w-36"
              value={row.type}
              onChange={(e) =>
                setRows(rows.map((r, j) => (j === i ? { ...r, type: e.target.value } : r)))
              }
            >
              {STATE_VARIABLE_TYPES.map((t) => (
                <option key={t} value={t}>{t}</option>
              ))}
            </select>
            <button
              type="button"
              disabled={readOnly}
              aria-label={`Remove state variable ${row.key || i + 1}`}
              title="Remove"
              className="inline-flex h-9 w-9 items-center justify-center rounded-xl text-surface-500 hover:bg-red-500/10 hover:text-red-400"
              onClick={() => setRows(rows.filter((_, j) => j !== i))}
            >
              <Trash2Icon size={14} />
            </button>
          </li>
        ))}
      </ul>

      {error && <p className="text-sm text-red-400" role="alert">{error}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={readOnly}
          className="btn-secondary inline-flex items-center gap-2 text-sm disabled:opacity-50"
          onClick={() => setRows([...rows, { key: '', type: 'string' }])}
        >
          <PlusIcon size={14} /> Add variable
        </button>
        <button
          type="button"
          className="btn-primary text-sm disabled:opacity-50"
          disabled={readOnly || save.isPending}
          onClick={submit}
        >
          {save.isPending ? 'Saving...' : 'Save state variables'}
        </button>
      </div>
    </section>
  )
}
