import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { BotIcon, EditIcon, PlayIcon, PlusIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import { fetchTeams } from '@/services/graphql'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import ActiveAgentsNotice from '@/components/ActiveAgentsNotice'
import RunSchedules from '@/components/RunSchedules'
import RunList, { type PublicRun } from '@/components/RunList'
import { postRunOutcome } from '@/api/runOutcome'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { formatCostUsd } from '../utils/cost'

interface TeamMember {
  agent_id: string
  agent_name?: string
  role: string
  description?: string
  tool_name?: string
}

interface Team {
  id: string
  name: string
  description?: string
  supervisor_agent_id: string
  members: TeamMember[]
  routing_mode: string
  max_handoffs: number
  max_retries_per_member: number
  created_at: string
}

interface Agent {
  id: string
  name: string
  description?: string
  status?: string
}

interface ChildRun {
  run_id: string
  agent_id: string
  agent_name: string
  role?: string
  status: string
  output?: string
  error?: string
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
}

interface TeamRunResult {
  run_id: string
  team_id: string
  status: string
  output?: string
  error?: string
  handoffs: number
  max_handoffs: number
  child_runs: ChildRun[]
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
  total_usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
}

const DEFAULT_FORM = {
  name: '',
  description: '',
  supervisor_agent_id: '',
  member_ids: [] as string[],
  member_roles: {} as Record<string, string>,
}

export default function Teams() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Agent Teams" description="Select a workspace to view agent teams" wsId={wsId}>
      {(wsId) => <TeamsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function TeamsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const isGuest = useIsGuest()
  // isLoading may not exist on the hook yet (another change adds it);
  // read it defensively so this page compiles either way.
  const { role, canWrite, isLoading: roleLoading } = useWorkspaceRole(wsId) as ReturnType<
    typeof useWorkspaceRole
  > & { isLoading?: boolean }
  // While the role is still unknown, canWrite is false, which used to
  // flash the viewer message and hide the New team button for members.
  // Detect it from the hook flag when present, else from the role
  // query itself: fetching with no data yet and no role resolved.
  const roleQueryState = qc.getQueryState(keys.workspaceRole(wsId))
  const roleUnknown =
    !isGuest &&
    !canWrite &&
    role == null &&
    (roleLoading === true ||
      (roleLoading === undefined &&
        roleQueryState?.fetchStatus === 'fetching' &&
        roleQueryState?.data === undefined))
  const [showCreate, setShowCreate] = useState(false)
  const [editing, setEditing] = useState<Team | null>(null)
  const [form, setForm] = useState(DEFAULT_FORM)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [runInput, setRunInput] = useState('')
  const [runError, setRunError] = useState<string | null>(null)
  const [runResult, setRunResult] = useState<TeamRunResult | null>(null)

  const { data: teamsData, isLoading, isError, refetch } = useQuery({
    queryKey: keys.teams(wsId),
    queryFn: () => fetchTeams({ workspaceId: wsId }),
    enabled: !!wsId,
  })
  const { data: agentsData, isLoading: agentsLoading } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })

  // The GraphQL fetcher returns a plain array (the old REST envelope
  // { teams: [...] } is gone with the migration).
  const teams: Team[] = teamsData ?? []
  const agents: Agent[] = Array.isArray(agentsData) ? agentsData : (agentsData?.agents ?? [])
  const selected = teams.find((t) => t.id === selectedId) ?? null
  const agentName = (id: string) => agents.find((a) => a.id === id)?.name ?? id

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/teams`, {
        name: form.name,
        description: form.description || undefined,
        supervisor_agent_id: form.supervisor_agent_id,
        members: form.member_ids.map((id) => ({
          agent_id: id,
          role: form.member_roles[id]?.trim() || 'member',
        })),
      }).then((r) => r.data),
    onSuccess: (data: Team) => {
      // Show the new team at once from the response, not when the
      // refetch lands (#455, same pattern as Orchestrators).
      if (data?.id) {
        const created: Team = {
          ...data,
          members: data.members ?? [],
          routing_mode: data.routing_mode ?? 'supervisor',
          max_handoffs: data.max_handoffs ?? 10,
          max_retries_per_member: data.max_retries_per_member ?? 1,
        }
        qc.setQueryData<Team[]>(keys.teams(wsId), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((t) => t.id === created.id)
            ? list.map((t) => (t.id === created.id ? { ...t, ...created } : t))
            : [...list, created]
        })
      }
      qc.invalidateQueries({ queryKey: keys.teams(wsId) })
      setShowCreate(false)
      setForm(DEFAULT_FORM)
      setSelectedId(data.id)
      toast.success('Team created', `"${data.name}" is ready.`)
    },
    onError: (err: unknown) => toast.error('Could not create team', apiErrorMessage(err)),
  })

  // Edit reuses the create modal prefilled; the backend PATCH and
  // DELETE have existed all along, the page just never called them.
  const openEdit = (team: Team) => {
    setForm({
      name: team.name,
      description: team.description ?? '',
      supervisor_agent_id: team.supervisor_agent_id,
      member_ids: team.members.map((m) => m.agent_id),
      member_roles: Object.fromEntries(team.members.map((m) => [m.agent_id, m.role])),
    })
    setEditing(team)
  }

  const closeForm = () => {
    setShowCreate(false)
    setEditing(null)
    setForm(DEFAULT_FORM)
  }

  const { mutate: update, isPending: updating } = useMutation({
    mutationFn: () =>
      api.patch(`/workspaces/${wsId}/teams/${editing?.id}`, {
        name: form.name,
        description: form.description,
        supervisor_agent_id: form.supervisor_agent_id,
        members: form.member_ids.map((id) => ({
          agent_id: id,
          role: form.member_roles[id]?.trim() || 'member',
        })),
      }).then((r) => r.data),
    onSuccess: (data: Team) => {
      if (data?.id) {
        qc.setQueryData<Team[]>(keys.teams(wsId), (old) =>
          (Array.isArray(old) ? old : []).map((t) =>
            t.id === data.id ? { ...t, ...data, members: data.members ?? t.members } : t,
          ),
        )
      }
      qc.invalidateQueries({ queryKey: keys.teams(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      closeForm()
      setSelectedId(data.id)
      toast.success('Team updated', `"${data.name}" is saved.`)
    },
    onError: (err: unknown) => toast.error('Could not update team', apiErrorMessage(err)),
  })

  const { mutate: deleteTeam, isPending: deleting } = useMutation({
    mutationFn: (team: Team) =>
      api.delete(`/workspaces/${wsId}/teams/${team.id}`).then((r) => r.data),
    onSuccess: (_data, team) => {
      qc.setQueryData<Team[]>(keys.teams(wsId), (old) =>
        (Array.isArray(old) ? old : []).filter((t) => t.id !== team.id),
      )
      qc.invalidateQueries({ queryKey: keys.teams(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      if (selectedId === team.id) {
        setSelectedId(null)
        setRunResult(null)
        setRunInput('')
      }
      if (editing?.id === team.id) closeForm()
      toast.success('Team deleted', `"${team.name}" was deleted. Its agents are untouched.`)
    },
    onError: (err: unknown) => toast.error('Could not delete team', apiErrorMessage(err)),
  })

  const { mutate: runTeam, isPending: running } = useMutation({
    mutationFn: (input: string) =>
      api.post<TeamRunResult>(`/workspaces/${wsId}/teams/${selectedId}/runs`, { input }).then((r) => r.data),
    onMutate: () => { setRunResult(null); setRunError(null) },
    onSuccess: (data) => {
      setRunResult(data)
      qc.invalidateQueries({ queryKey: keys.teamRuns(wsId, selectedId) })
      invalidateSpend(qc, wsId)
      if (data.status !== 'completed') {
        toast.error('Team run failed', data.error || 'The supervisor run failed.')
      }
    },
    onError: (err: unknown) => {
      const message = apiErrorMessage(err, 'Could not run team')
      setRunError(message)
      toast.error('Could not run team', message)
    },
  })

  // Runs for the selected team, newest first, with trigger source.
  const { data: teamRunsData } = useQuery({
    queryKey: keys.teamRuns(wsId, selectedId),
    queryFn: () =>
      api.get(`/workspaces/${wsId}/teams/${selectedId}/runs`).then((r) => r.data),
    enabled: !!wsId && !!selectedId,
  })
  const teamRuns: PublicRun[] = Array.isArray(teamRunsData?.runs) ? teamRunsData.runs : []

  const toggleMember = (id: string) => {
    setForm((f) => ({
      ...f,
      member_ids: f.member_ids.includes(id)
        ? f.member_ids.filter((m) => m !== id)
        : [...f.member_ids, id],
    }))
  }

  const pickedInactive = agents.some(
    (a) => a.status != null && a.status !== 'active' &&
      (a.id === form.supervisor_agent_id || form.member_ids.includes(a.id)),
  )
  const canCreate =
    form.name.trim() !== '' && form.supervisor_agent_id !== '' && form.member_ids.length > 0 && !pickedInactive

  return (
    <div className="space-y-6">
      <PageHeader
        title="Agent Teams"
        subtitle="A supervisor agent that delegates to member agents, then synthesizes their results. Supervisor routing only for now."
        actions={
          isGuest ? (
            <Link
              to="/login?next=/teams&reason=Creating+teams+needs+an+account"
              className="btn-primary flex items-center gap-2"
              title="Creating teams needs an account"
            >
              Sign in to create a team
            </Link>
          ) : roleUnknown ? (
            <span className="text-sm text-[var(--hatch-widget-muted)]" aria-busy="true">
              Checking your role...
            </span>
          ) : canWrite && !agentsLoading && agents.length === 0 ? (
            <Link to="/agents" className="btn-primary flex items-center gap-2">
              Create an agent first
            </Link>
          ) : canWrite ? (
            <button
              type="button"
              className="btn-primary flex items-center gap-2"
              onClick={() => setShowCreate(true)}
            >
              <PlusIcon size={16} /> New team
            </button>
          ) : undefined
        }
      />

      {isError && teams.length > 0 && <StaleBadge onRetry={refetch} />}
      {isLoading ? (
        <div className="grid gap-4 md:grid-cols-2"><SkeletonCard /><SkeletonCard /></div>
      ) : isError && teams.length === 0 ? (
        <ListErrorCard title="Could not load teams" onRetry={refetch} />
      ) : teams.length === 0 ? (
        <EmptyState
          icon={<BotIcon size={24} />}
          title="No teams yet"
          description={
            agents.length === 0
              ? 'A team is a supervisor agent plus member agents. Create an agent first, then come back and build the team around it.'
              : 'Create a team: pick a supervisor agent and the member agents it can delegate to. Runs and schedules live on each team, and appear here once a team exists.'
          }
          action={
            isGuest ? (
              <Link to="/login?next=/teams&reason=Creating+teams+needs+an+account" className="btn-primary">
                Sign in to create a team
              </Link>
            ) : roleUnknown ? (
              <p className="text-sm text-[var(--hatch-widget-muted)]" aria-busy="true">
                Checking your role...
              </p>
            ) : !canWrite ? (
              <p className="text-sm text-[var(--hatch-widget-muted)]">
                Viewers can look, but creating and running teams needs a member role.
              </p>
            ) : agents.length === 0 ? (
              <Link to="/agents" className="btn-primary">Create an agent first</Link>
            ) : (
              <button onClick={() => setShowCreate(true)} className="btn-primary">New team</button>
            )
          }
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-3">
            {teams.map((team) => (
              <div
                key={team.id}
                className={`card w-full text-left ${selectedId === team.id ? 'ring-2 ring-[var(--hatch-widget-accent)]' : ''}`}
              >
              <button
                type="button"
                onClick={() => { setSelectedId(team.id); setRunResult(null) }}
                className="w-full text-left"
              >
                <div className="font-medium">{team.name}</div>
                {team.description && (
                  <p className="text-sm text-[var(--hatch-widget-muted)]">{team.description}</p>
                )}
                <p className="mt-1 text-sm">
                  Supervisor: {agentName(team.supervisor_agent_id)}
                </p>
                <p className="text-sm text-[var(--hatch-widget-muted)]">
                  Members: {team.members.map((m) => `${m.agent_name ?? agentName(m.agent_id)} (${m.role})`).join(', ')}
                </p>
                <p className="text-xs text-[var(--hatch-widget-muted)]">
                  Supervisor routing, max {team.max_handoffs} handoffs per run
                </p>
              </button>
              {canWrite && !isGuest && (
                <div className="mt-3 flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => openEdit(team)}
                    className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3"
                  >
                    <EditIcon size={14} /> Edit
                  </button>
                  <button
                    type="button"
                    disabled={deleting}
                    onClick={() => confirm.danger(
                      'Delete team?',
                      `Delete "${team.name}"? The supervisor and member agents stay in the workspace; only the team is removed.`,
                      async () => deleteTeam(team),
                      'Delete Team',
                    )}
                    className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3 text-red-400 hover:text-red-300"
                  >
                    <Trash2Icon size={14} /> Delete
                  </button>
                </div>
              )}
              </div>
            ))}
          </div>

          {selected && (
            <div className="space-y-4">
            <div className="card space-y-4">
              <h2 className="font-medium">Run {selected.name}</h2>
              <textarea
                value={runInput}
                onChange={(e) => setRunInput(e.target.value)}
                placeholder="What should the team do? e.g. Write a short brief on fusion energy milestones."
                rows={3}
                className="input-field w-full"
              />
              {canWrite && !isGuest ? (
                <button
                  type="button"
                  className="btn-primary"
                  disabled={running || runInput.trim() === ''}
                  onClick={() => runTeam(runInput.trim())}
                >
                  {running ? 'Running...' : 'Run team'}
                </button>
              ) : roleUnknown ? (
                <p className="text-sm text-[var(--hatch-widget-muted)]" aria-busy="true">
                  Checking your role...
                </p>
              ) : (
                <p className="text-sm text-[var(--hatch-widget-muted)]">
                  Running a team needs a member role in this workspace.
                </p>
              )}
              <Link
                to={`/playground?type=team&teamId=${encodeURIComponent(selected.id)}`}
                className="btn-secondary flex items-center gap-2 text-sm"
              >
                <PlayIcon size={14} /> Open in Playground
              </Link>
              {runError && (
                <div className="rounded-xl border border-red-500/30 bg-red-500/10 p-3" role="alert">
                  <p className="text-sm text-red-300 break-words whitespace-pre-wrap">{runError}</p>
                  <p className="mt-2 flex flex-wrap gap-3 text-xs">
                    <Link to="/logs" className="text-primary-400 hover:underline">View logs</Link>
                    <Link to="/graphs" className="text-primary-400 hover:underline">View traces</Link>
                    <Link to="/providers" className="text-primary-400 hover:underline">Check provider keys</Link>
                  </p>
                </div>
              )}
              {runResult && (
                <div className="space-y-3">
                  <p className="text-sm">
                    Status: <strong>{runResult.status}</strong>
                    {' · '}Handoffs: {runResult.handoffs}/{runResult.max_handoffs}
                    {' · '}Total: {runResult.total_usage?.total_tokens ?? 0} tokens, {formatCostUsd(runResult.total_usage?.cost_usd)}
                  </p>
                  {runResult.output && (
                    <div>
                      <p className="microlabel">Final answer</p>
                      <p className="whitespace-pre-wrap text-sm">{runResult.output}</p>
                    </div>
                  )}
                  {runResult.error && (
                    <p className="text-sm text-red-600 break-words whitespace-pre-wrap" role="alert">{runResult.error}</p>
                  )}
                  <div>
                    <p className="microlabel">Sub-runs</p>
                    <ul className="space-y-2">
                      {runResult.child_runs.map((child) => (
                        <li key={child.run_id} className="rounded border border-[var(--hatch-widget-border)] p-2 text-sm">
                          <p>
                            <strong>{child.agent_name}</strong> ({child.role}) - {child.status}
                            {' · '}{child.usage?.total_tokens ?? 0} tokens, {formatCostUsd(child.usage?.cost_usd)}
                          </p>
                          {child.output && <p className="whitespace-pre-wrap text-[var(--hatch-widget-muted)]">{child.output}</p>}
                          {child.error && <p className="text-red-600 break-words whitespace-pre-wrap">{child.error}</p>}
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}
            </div>

            <div className="card space-y-3">
              <h3 className="font-medium">Runs</h3>
              <RunList
                runs={teamRuns}
                onExpand={async (runId) =>
                  api
                    .get(`/workspaces/${wsId}/teams/${selected.id}/runs/${runId}`)
                    .then((r) => r.data as PublicRun)
                    .catch(() => null)
                }
                onOutcome={async (runId, outcome, note) => {
                  try {
                    const updated = await postRunOutcome(wsId, runId, outcome, note)
                    toast.success(outcome ? `Run marked ${outcome}` : 'Outcome cleared')
                    return updated
                  } catch (err) {
                    toast.error('Could not mark outcome', apiErrorMessage(err))
                    throw err
                  }
                }}
              />
            </div>

            <div className="card space-y-3">
              <RunSchedules
                wsId={wsId}
                targetType="team"
                targetId={selected.id}
                targetName={selected.name}
              />
            </div>
            </div>
          )}
        </div>
      )}

      {(showCreate || editing) && canWrite && !isGuest && (
        <CreateModal
          title={editing ? 'Edit team' : 'New team'}
          onClose={closeForm}
          footer={
            <>
              <button onClick={closeForm} className="btn-secondary">Cancel</button>
              {editing ? (
                <button onClick={() => update()} disabled={!canCreate || updating} className="btn-primary flex items-center justify-center gap-2">
                  {updating ? 'Saving...' : 'Save changes'}
                </button>
              ) : (
                <button onClick={() => create()} disabled={!canCreate || creating} className="btn-primary flex items-center justify-center gap-2">
                  {creating ? 'Creating...' : <><PlusIcon size={16} />Create team</>}
                </button>
              )}
            </>
          }
        >
          {agents.length === 0 ? (
            <div className="space-y-3">
              <p className="text-sm">
                A team needs a supervisor agent and at least one member
                agent, and this workspace has no agents yet.
              </p>
              <Link to="/agents" className="btn-primary inline-flex">
                Create an agent first
              </Link>
            </div>
          ) : (
          <>
          <ActiveAgentsNotice wsId={wsId} agents={agents} kind="team" />
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label>
            <input
              type="text"
              className="input-field w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="Brief Team"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label>
            <input
              type="text"
              className="input-field w-full"
              value={form.description}
              onChange={(e) => setForm({ ...form, description: e.target.value })}
              placeholder="Research then write"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Supervisor agent</label>
            <select
              className="input-field w-full"
              value={form.supervisor_agent_id}
              onChange={(e) => setForm({ ...form, supervisor_agent_id: e.target.value })}
            >
              <option value="">Pick a supervisor agent</option>
              {agents.map((a) => (
                <option key={a.id} value={a.id} disabled={a.status != null && a.status !== 'active' && form.supervisor_agent_id !== a.id}>
                  {a.name}{a.status != null && a.status !== 'active' ? ` (${a.status}, activate to use)` : ''}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Members (role each)</label>
            <div className="space-y-2">
              {agents
                .filter((a) => a.id !== form.supervisor_agent_id)
                .map((a) => (
                  <label key={a.id} className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={form.member_ids.includes(a.id)}
                      disabled={a.status != null && a.status !== 'active' && !form.member_ids.includes(a.id)}
                      onChange={() => toggleMember(a.id)}
                    />
                    <span className="w-32 min-w-0 break-words" title={a.name}>{a.name}{a.status != null && a.status !== 'active' ? ` (${a.status})` : ''}</span>
                    <input
                      type="text"
                      className="input-field flex-1"
                      placeholder="role, e.g. researcher"
                      value={form.member_roles[a.id] ?? ''}
                      onChange={(e) =>
                        setForm((f) => ({
                          ...f,
                          member_roles: { ...f.member_roles, [a.id]: e.target.value },
                        }))
                      }
                    />
                  </label>
                ))}
            </div>
            <p className="mt-1 text-xs text-surface-500">
              Only supervisor routing exists for now. Sequential and parallel come later.
            </p>
          </div>
          </>
          )}
        </CreateModal>
      )}
    </div>
  )
}
