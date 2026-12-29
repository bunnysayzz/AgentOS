import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { BotIcon, EditIcon, PlayIcon, PlusIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import { fetchOrchestrators, type ListOrchestrator } from '@/services/graphql'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { confirm } from '@/stores/confirmStore'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import ActiveAgentsNotice from '@/components/ActiveAgentsNotice'
import RunList, { type PublicRun } from '@/components/RunList'
import { postRunOutcome } from '@/api/runOutcome'
import RunSchedules from '@/components/RunSchedules'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { formatCostUsd } from '../utils/cost'

interface OrchestratorMember {
  agent_id: string
  agent_name?: string
  role: string
  description?: string
  tool_name?: string
  order?: number
  deleted?: boolean
}

interface Orchestrator {
  id: string
  name: string
  description?: string
  supervisor_agent_id?: string | null
  supervisor_agent_name?: string | null
  supervisor_deleted?: boolean
  members: OrchestratorMember[]
  strategy: string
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

interface OrchestratorRunResult {
  run_id: string
  orchestrator_id: string
  strategy: string
  status: string
  output?: string
  error?: string
  handoffs: number
  max_handoffs: number
  child_runs: ChildRun[]
  usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
  total_usage: { prompt_tokens: number; completion_tokens: number; total_tokens: number; cost_usd: number }
}

const STRATEGIES = [
  {
    id: 'supervisor',
    label: 'Supervisor',
    hint: 'One agent delegates to members and synthesizes their results.',
  },
  {
    id: 'sequential',
    label: 'Sequential',
    hint: 'Members run in order, each on the last one\u2019s output.',
  },
  {
    id: 'parallel',
    label: 'Parallel',
    hint: 'All members run at once, then their results are combined.',
  },
]

const DEFAULT_FORM = {
  name: '',
  description: '',
  strategy: 'supervisor',
  supervisor_agent_id: '',
  member_ids: [] as string[],
  member_roles: {} as Record<string, string>,
}

export default function Orchestrators() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Orchestrators" description="Select a workspace to view orchestrators" wsId={wsId}>
      {(wsId) => <OrchestratorsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function OrchestratorsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [searchParams, setSearchParams] = useSearchParams()
  const isGuest = useIsGuest()
  const { canWrite, isLoading: roleLoading } = useWorkspaceRole(wsId)
  const [showCreate, setShowCreate] = useState(false)
  const [editing, setEditing] = useState<Orchestrator | null>(null)
  const [showAdvanced, setShowAdvanced] = useState(false)
  const [form, setForm] = useState(DEFAULT_FORM)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [runInput, setRunInput] = useState('')
  const [runError, setRunError] = useState<string | null>(null)
  const [runResult, setRunResult] = useState<OrchestratorRunResult | null>(null)

  const { data: orchestratorsData, isLoading, isError, refetch } = useQuery({
    queryKey: keys.orchestrators(wsId),
    queryFn: () => fetchOrchestrators({ workspaceId: wsId }),
    enabled: !!wsId,
  })
  const { data: agentsData } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })

  // The GraphQL fetcher returns a plain array (the old REST envelope
  // { orchestrators: [...] } is gone with the migration).
  const orchestrators: Orchestrator[] = orchestratorsData ?? []
  const agents: Agent[] = Array.isArray(agentsData) ? agentsData : (agentsData?.agents ?? [])
  const selected = orchestrators.find((o) => o.id === selectedId) ?? null
  const agentName = (id: string) => agents.find((a) => a.id === id)?.name ?? (agentsData ? 'Deleted agent' : 'Agent')

  // Deep link from an agent page (?selected=<id>): select that
  // orchestrator once the list loads, then drop the param so the URL
  // stays clean. Only applies while nothing is selected yet.
  const selectedParam = searchParams.get('selected')
  useEffect(() => {
    if (selectedId || !selectedParam) return
    if (!orchestrators.some((o) => o.id === selectedParam)) return
    setSelectedId(selectedParam)
    const next = new URLSearchParams(searchParams)
    next.delete('selected')
    setSearchParams(next, { replace: true })
  }, [orchestrators, selectedParam, selectedId, searchParams, setSearchParams])

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: () =>
      api.post(`/workspaces/${wsId}/orchestrators`, {
        name: form.name,
        description: form.description || undefined,
        strategy: form.strategy,
        supervisor_agent_id: form.supervisor_agent_id || undefined,
        members: form.member_ids.map((id) => ({
          agent_id: id,
          role: form.member_roles[id]?.trim() || 'member',
        })),
      }).then((r) => r.data),
    onSuccess: (data: Orchestrator) => {
      // Same #218 pattern as the workspaces list: put the new row in
      // the cache now, so selecting it below shows the detail at once
      // instead of "No orchestrators yet" until the refetch lands.
      if (data?.id) {
        const created: ListOrchestrator = {
          id: data.id,
          name: data.name,
          description: data.description,
          supervisor_agent_id: data.supervisor_agent_id ?? null,
          supervisor_agent_name: data.supervisor_agent_name ?? undefined,
          supervisor_deleted: data.supervisor_deleted ?? false,
          members: (data.members ?? []).map((m) => ({
            agent_id: m.agent_id,
            agent_name: m.agent_name,
            role: m.role,
            description: m.description,
            tool_name: m.tool_name,
            order: m.order,
            deleted: m.deleted ?? false,
          })),
          strategy: data.strategy,
          max_handoffs: data.max_handoffs,
          max_retries_per_member: data.max_retries_per_member,
          created_at: data.created_at,
        }
        qc.setQueryData<ListOrchestrator[]>(keys.orchestrators(wsId), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((o) => o.id === created.id) ? list : [...list, created]
        })
      }
      qc.invalidateQueries({ queryKey: keys.orchestrators(wsId) })
      setShowCreate(false)
      setForm(DEFAULT_FORM)
      setSelectedId(data.id)
      toast.success('Orchestrator created', `"${data.name}" is ready.`)
    },
    onError: (err: unknown) => toast.error('Could not create orchestrator', apiErrorMessage(err)),
  })

  // Edit reuses the create modal prefilled (#500). The old "Edit in
  // canvas" created an empty same-named workflow and opened its
  // canvas, which showed no supervisor/members and a DAG error.
  const openEdit = (orch: Orchestrator) => {
    const members = [...orch.members].sort((a, b) => (a.order ?? 0) - (b.order ?? 0))
    setForm({
      name: orch.name,
      description: orch.description ?? '',
      strategy: orch.strategy || 'supervisor',
      supervisor_agent_id: orch.supervisor_deleted ? '' : (orch.supervisor_agent_id ?? ''),
      member_ids: members.filter((m) => !m.deleted).map((m) => m.agent_id),
      member_roles: Object.fromEntries(members.map((m) => [m.agent_id, m.role || 'member'])),
    })
    setShowAdvanced(orch.strategy !== 'supervisor')
    setEditing(orch)
  }

  const closeForm = () => {
    setShowCreate(false)
    setEditing(null)
    setForm(DEFAULT_FORM)
  }

  const { mutate: update, isPending: updating } = useMutation({
    mutationFn: () =>
      api.patch(`/workspaces/${wsId}/orchestrators/${editing?.id}`, {
        name: form.name,
        description: form.description || null,
        strategy: form.strategy,
        supervisor_agent_id: form.supervisor_agent_id || null,
        members: form.member_ids.map((id) => ({
          agent_id: id,
          role: form.member_roles[id]?.trim() || 'member',
        })),
      }).then((r) => r.data),
    onSuccess: (data: Orchestrator) => {
      if (data?.id) {
        qc.setQueryData<ListOrchestrator[]>(keys.orchestrators(wsId), (old) =>
          (Array.isArray(old) ? old : []).map((o) =>
            o.id === data.id
              ? {
                  ...o,
                  name: data.name,
                  description: data.description,
                  supervisor_agent_id: data.supervisor_agent_id ?? null,
                  supervisor_agent_name: data.supervisor_agent_name ?? undefined,
                  supervisor_deleted: data.supervisor_deleted ?? false,
                  members: (data.members ?? []).map((m) => ({
                    agent_id: m.agent_id,
                    agent_name: m.agent_name,
                    role: m.role,
                    description: m.description,
                    tool_name: m.tool_name,
                    order: m.order,
                    deleted: m.deleted ?? false,
                  })),
                  strategy: data.strategy,
                }
              : o,
          ),
        )
      }
      qc.invalidateQueries({ queryKey: keys.orchestrators(wsId) })
      closeForm()
      setSelectedId(data.id)
      toast.success('Orchestrator updated', `"${data.name}" is saved.`)
    },
    onError: (err: unknown) => toast.error('Could not update orchestrator', apiErrorMessage(err)),
  })

  const { mutate: runOrchestrator, isPending: running } = useMutation({
    mutationFn: (input: string) =>
      api.post<OrchestratorRunResult>(`/workspaces/${wsId}/orchestrators/${selectedId}/runs`, { input }).then((r) => r.data),
    onMutate: () => { setRunResult(null); setRunError(null) },
    onSuccess: (data) => {
      setRunResult(data)
      qc.invalidateQueries({ queryKey: keys.orchestratorRuns(wsId, selectedId) })
      invalidateSpend(qc, wsId)
      if (data.status !== 'completed') {
        toast.error('Orchestrator run failed', data.error || 'The orchestrator run failed.')
      }
    },
    onError: (err: unknown) => {
      const message = apiErrorMessage(err, 'Could not run orchestrator')
      setRunError(message)
      // A failed attempt is recorded server-side (#454): refresh the
      // runs list so it does not keep saying "No runs yet".
      qc.invalidateQueries({ queryKey: keys.orchestratorRuns(wsId, selectedId) })
      invalidateSpend(qc, wsId)
      toast.error('Could not run orchestrator', message)
    },
  })

  // ── Delete an orchestrator ──
  // The backend endpoint existed all along; the page just never
  // called it, so the card had no delete control and selecting it
  // only opened the run panel. Member+ may delete (the API enforces
  // it); guests never see the button. Deleting the selected one
  // clears the detail panel instead of leaving it pointing at a
  // row that is gone.
  const { mutate: deleteOrchestrator, isPending: deleting } = useMutation({
    mutationFn: (id: string) => api.delete(`/workspaces/${wsId}/orchestrators/${id}`),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: keys.orchestrators(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      if (selectedId === id) {
        setSelectedId(null)
        setRunResult(null)
      }
      toast.success('Orchestrator deleted', 'The orchestrator was deleted.')
    },
    onError: (err: unknown) => toast.error('Could not delete orchestrator', apiErrorMessage(err)),
  })

  // Runs for the selected orchestrator, newest first, with trigger source.
  const { data: orchestratorRunsData } = useQuery({
    queryKey: keys.orchestratorRuns(wsId, selectedId),
    queryFn: () =>
      api.get(`/workspaces/${wsId}/orchestrators/${selectedId}/runs`).then((r) => r.data),
    enabled: !!wsId && !!selectedId,
  })
  const orchestratorRuns: PublicRun[] = Array.isArray(orchestratorRunsData?.runs) ? orchestratorRunsData.runs : []

  const toggleMember = (id: string) => {
    setForm((f) => ({
      ...f,
      member_ids: f.member_ids.includes(id)
        ? f.member_ids.filter((m) => m !== id)
        // Member order is the order they were checked: no Up/Down
        // controls, the list below already reads in that order.
        : [...f.member_ids, id],
    }))
  }

  const supervisorRequired = form.strategy === 'supervisor'
  const pickedInactive = agents.some(
    (a) => a.status != null && a.status !== 'active' &&
      (a.id === form.supervisor_agent_id || form.member_ids.includes(a.id)),
  )
  const canCreate =
    form.name.trim() !== '' &&
    (!supervisorRequired || form.supervisor_agent_id !== '') &&
    form.member_ids.length > 0 &&
    !pickedInactive

  return (
    <div className="space-y-6">
      <PageHeader
        title="Orchestrators"
        subtitle="Run agents together: a supervisor that delegates, a pipeline in order, or everyone at once."
        actions={
          isGuest ? (
            <Link
              to="/login?next=/orchestrators&reason=Creating+orchestrators+needs+an+account"
              className="btn-primary flex items-center gap-2"
              title="Creating orchestrators needs an account"
            >
              Sign in to create an orchestrator
            </Link>
          ) : roleLoading ? (
            // Role still loading (#458): neutral disabled, never a
            // "needs a member role" flash at someone who can write.
            <button
              type="button"
              disabled
              aria-busy="true"
              className="btn-primary flex items-center gap-2 opacity-60"
            >
              <PlusIcon size={16} /> New orchestrator
            </button>
          ) : canWrite ? (
            <button
              type="button"
              className="btn-primary flex items-center gap-2"
              onClick={() => setShowCreate(true)}
            >
              <PlusIcon size={16} /> New orchestrator
            </button>
          ) : (
            <button
              type="button"
              disabled
              title="Creating orchestrators needs a member role"
              className="btn-primary flex items-center gap-2"
            >
              <PlusIcon size={16} /> New orchestrator
            </button>
          )
        }
      />

      <p className="text-sm text-[var(--hatch-widget-muted)]">
        Members must be agents. An orchestrator cannot be a member of another orchestrator.
      </p>

      {isError && orchestrators.length > 0 && <StaleBadge onRetry={refetch} />}
      {isLoading ? (
        <div className="grid gap-4 md:grid-cols-2"><SkeletonCard /><SkeletonCard /></div>
      ) : isError && orchestrators.length === 0 ? (
        <ListErrorCard title="Could not load orchestrators" onRetry={refetch} />
      ) : orchestrators.length === 0 ? (
        <EmptyState
          icon={<BotIcon size={24} />}
          title="No orchestrators yet"
          description="Create an orchestrator: pick a supervisor and the member agents it runs. Runs live on each orchestrator, and appear here once one exists."
          action={isGuest ? (
            <Link to="/login?next=/orchestrators&reason=Creating+orchestrators+needs+an+account" className="btn-primary">Sign in to create an orchestrator</Link>
          ) : roleLoading ? (
            <button type="button" disabled aria-busy="true" className="btn-primary opacity-60">New orchestrator</button>
          ) : canWrite ? (
            <button onClick={() => setShowCreate(true)} className="btn-primary">New orchestrator</button>
          ) : (
            <p className="text-sm text-[var(--hatch-widget-muted)]">Viewers can look, but creating orchestrators needs a member role.</p>
          )}
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-3">
            {orchestrators.map((orchestrator) => (
              <div
                key={orchestrator.id}
                role="button"
                tabIndex={0}
                onClick={() => { setSelectedId(orchestrator.id); setRunResult(null) }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    setSelectedId(orchestrator.id)
                    setRunResult(null)
                  }
                }}
                className={`card w-full cursor-pointer text-left ${selectedId === orchestrator.id ? 'ring-2 ring-[var(--hatch-widget-accent)]' : ''}`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="font-medium">{orchestrator.name}</div>
                  {canWrite && (
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); confirm.danger('Delete orchestrator?', `Delete "${orchestrator.name}"? This cannot be undone.`, async () => deleteOrchestrator(orchestrator.id), 'Delete orchestrator') }}
                      className="shrink-0 p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                      title="Delete orchestrator"
                      aria-label={`Delete ${orchestrator.name}`}
                    >
                      <Trash2Icon size={15} />
                    </button>
                  )}
                </div>
                {orchestrator.description && (
                  <p className="text-sm text-[var(--hatch-widget-muted)]">{orchestrator.description}</p>
                )}
                {orchestrator.supervisor_agent_id && (
                  <p className="mt-1 text-sm">
                    Supervisor: {orchestrator.supervisor_agent_name ?? agentName(orchestrator.supervisor_agent_id)}
                    {orchestrator.supervisor_deleted ? ' (deleted)' : ''}
                  </p>
                )}
                <p className="text-sm text-[var(--hatch-widget-muted)]">
                  Members: {orchestrator.members.map((m) => {
                    const name = agents.find((a) => a.id === m.agent_id)?.name ?? m.agent_name ?? 'Deleted agent'
                    return m.deleted ? `${name} (deleted)` : name
                  }).join(', ')}
                </p>
                <p className="text-xs text-[var(--hatch-widget-muted)]">
                  {orchestrator.strategy} strategy, max {orchestrator.max_handoffs} handoffs per run
                </p>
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
                placeholder="What should the orchestrator do? e.g. Research fusion energy, then write a short brief."
                rows={3}
                className="input-field w-full"
              />
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={running || runInput.trim() === ''}
                  onClick={() => runOrchestrator(runInput.trim())}
                >
                  {running ? 'Running...' : 'Run orchestrator'}
                </button>
                <Link
                  to={`/playground?type=orchestrator&orchestratorId=${encodeURIComponent(selected.id)}`}
                  className="btn-secondary flex items-center gap-2 text-sm"
                >
                  <PlayIcon size={14} /> Open in Playground
                </Link>
                {canWrite && (
                  <button
                    type="button"
                    className="btn-secondary flex items-center gap-2 text-sm"
                    onClick={() => openEdit(selected)}
                  >
                    <EditIcon size={14} /> Edit
                  </button>
                )}
                {canWrite && (
                  <button
                    type="button"
                    className="btn-secondary flex items-center gap-2 text-sm text-red-400 hover:text-red-300"
                    disabled={deleting}
                    onClick={() => confirm.danger('Delete orchestrator?', `Delete "${selected.name}"? This cannot be undone.`, async () => deleteOrchestrator(selected.id), 'Delete orchestrator')}
                  >
                    <Trash2Icon size={14} /> {deleting ? 'Deleting…' : 'Delete'}
                  </button>
                )}
              </div>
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
                    {' · '}Strategy: {runResult.strategy}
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
                runs={orchestratorRuns}
                onExpand={async (runId) =>
                  api
                    .get(`/workspaces/${wsId}/orchestrators/${selected.id}/runs/${runId}`)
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
                targetType="orchestrator"
                targetId={selected.id}
                targetName={selected.name}
              />
            </div>
            </div>
          )}
        </div>
      )}

      {(showCreate || editing) && (
        <CreateModal
          title={editing ? 'Edit orchestrator' : 'New orchestrator'}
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
                  {creating ? 'Creating...' : <><PlusIcon size={16} />Create orchestrator</>}
                </button>
              )}
            </>
          }
        >
          <ActiveAgentsNotice wsId={wsId} agents={agents} kind="orchestrator" />
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label>
            <input
              type="text"
              className="input-field w-full"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="Fusion Pipeline"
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
          {/* Strategy hides behind Advanced: Supervisor is the
              default, and most orchestrators never need the choice. */}
          <div>
            <button
              type="button"
              onClick={() => setShowAdvanced((v) => !v)}
              aria-expanded={showAdvanced}
              className="text-sm text-primary-400 hover:text-primary-300 transition-colors"
            >
              {showAdvanced ? 'Hide advanced options' : 'Advanced options'}
            </button>
          </div>
          {showAdvanced && (
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Strategy</label>
              <div className="space-y-2">
                {STRATEGIES.map((s) => (
                  <label key={s.id} className="flex items-start gap-2 text-sm">
                    <input
                      type="radio"
                      name="strategy"
                      value={s.id}
                      checked={form.strategy === s.id}
                      onChange={() => setForm({ ...form, strategy: s.id })}
                      className="mt-1"
                    />
                    <span>
                      <span className="font-medium">{s.label}</span>
                      <span className="block text-xs text-surface-500">{s.hint}</span>
                    </span>
                  </label>
                ))}
              </div>
            </div>
          )}
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">
              Supervisor agent {supervisorRequired ? '' : '(optional, used for synthesis)'}
            </label>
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
            {!supervisorRequired && (
              <p className="mt-1 text-xs text-surface-500">
                Without a supervisor, sequential runs end with the last member, and parallel runs join the member outputs.
              </p>
            )}
          </div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Members</label>
            <p className="mb-2 text-xs text-surface-500">
              Members must be agents. An orchestrator cannot be a member of another orchestrator.
              Members run in the order you check them.
            </p>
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
                    <span className="truncate">{a.name}{a.status != null && a.status !== 'active' ? ` (${a.status}, activate to use)` : ''}</span>
                  </label>
                ))}
            </div>
          </div>
        </CreateModal>
      )}
    </div>
  )
}
