import { Link } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { keys } from '@/api/keys'

export interface NoticeAgent {
  id: string
  name: string
  status?: string
}

/**
 * Why Create is disabled in team/orchestrator dialogs (#489): both
 * need at least two active agents (a supervisor plus a member, or
 * two members). Draft agents are named with an inline Activate, so
 * the dialog is never a dead end.
 */
export default function ActiveAgentsNotice({
  wsId,
  agents,
  kind,
}: {
  wsId: string
  agents: NoticeAgent[]
  kind: 'team' | 'orchestrator'
}) {
  const qc = useQueryClient()
  const active = agents.filter((a) => a.status == null || a.status === 'active')
  const inactive = agents.filter((a) => a.status != null && a.status !== 'active')
  const activate = useMutation({
    mutationFn: (agentId: string) =>
      api.patch(`/workspaces/${wsId}/agents/${agentId}`, { status: 'active' }).then((r) => r.data),
    onSuccess: (_data, agentId) => {
      const name = agents.find((a) => a.id === agentId)?.name || 'Agent'
      qc.setQueryData<NoticeAgent[]>(keys.agents(wsId), (old) =>
        Array.isArray(old) ? old.map((a) => (a.id === agentId ? { ...a, status: 'active' } : a)) : old,
      )
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      toast.success('Agent activated', `"${name}" can be picked now.`)
    },
    onError: (err: unknown) => toast.error('Could not activate agent', apiErrorMessage(err)),
  })

  if (active.length >= 2) return null
  return (
    <div
      className="rounded-xl border border-amber-500/30 bg-amber-500/5 px-3.5 py-3 space-y-2"
      data-testid="active-agents-notice"
      role="status"
    >
      <p className="text-sm text-surface-200">
        A {kind} needs at least 2 active agents
        {kind === 'team' ? ' (a supervisor and at least one member)' : ' (a supervisor and a member, or two members)'}.
        {' '}This workspace has {active.length} active agent{active.length === 1 ? '' : 's'}
        {active.length > 0 ? ` (${active.map((a) => a.name).join(', ')})` : ''}, so Create stays
        disabled until another agent is active.
      </p>
      {inactive.length > 0 ? (
        <div className="space-y-1.5">
          <p className="text-xs text-surface-400">Activate one of these draft agents:</p>
          {inactive.map((a) => (
            <div key={a.id} className="flex items-center gap-2 text-sm">
              <span className="truncate">
                {a.name} <span className="text-surface-500">({a.status})</span>
              </span>
              <button
                type="button"
                className="btn-secondary text-xs py-1 px-2.5 ml-auto"
                disabled={activate.isPending && activate.variables === a.id}
                onClick={() => activate.mutate(a.id)}
                data-testid={`activate-agent-${a.id}`}
              >
                {activate.isPending && activate.variables === a.id ? 'Activating…' : 'Activate'}
              </button>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-xs text-surface-400">
          <Link to="/agents" className="text-primary-400 hover:underline">Create another agent</Link>{' '}
          and activate it, then come back.
        </p>
      )}
    </div>
  )
}
