import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { buildRunContinuePath } from '@/api/streaming'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useIsGuest } from '@/utils/guest'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import ChatInterface, { type RunEvent } from '@/components/ChatInterface'
import RunInspector, { type RunUsage } from '@/components/RunInspector'
import type { PublicRun } from '@/components/RunList'
import { postRunOutcome } from '@/api/runOutcome'
import TabBar from '@/components/TabBar'
import { BotIcon, GitBranchIcon, LogInIcon, PlayIcon, UsersIcon } from '@/components/Icons'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'

type PlaygroundKind = 'agent' | 'orchestrator' | 'team'

interface AgentItem {
  id: string
  name: string
  status?: string
}

interface OrchestratorItem {
  id: string
  name: string
  strategy?: string
}

interface TeamItem {
  id: string
  name: string
}

function normalizeUsage(u: RunEvent['usage']): RunUsage {
  return {
    prompt_tokens: u?.prompt_tokens ?? 0,
    completion_tokens: u?.completion_tokens ?? 0,
    total_tokens: u?.total_tokens ?? (u?.prompt_tokens ?? 0) + (u?.completion_tokens ?? 0),
    cost_usd: u?.cost_usd ?? 0,
  }
}

export default function Playground() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Playground" description="Select a workspace to test agents" wsId={wsId}>
      {(wsId) => <PlaygroundContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function PlaygroundContent({ wsId }: { wsId: string }) {
  const isGuest = useIsGuest()
  const [searchParams] = useSearchParams()
  const [kind, setKind] = useState<PlaygroundKind>('agent')
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [liveEvents, setLiveEvents] = useState<RunEvent[]>([])
  const [runId, setRunId] = useState<string | null>(null)
  const [status, setStatus] = useState<string | null>(null)
  const [usage, setUsage] = useState<RunUsage | null>(null)
  const [trace, setTrace] = useState<PublicRun | null>(null)
  const [traceLoading, setTraceLoading] = useState(false)
  const [traceFailed, setTraceFailed] = useState(false)

  const { data: agentsData, isPending: agentsPending } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const { data: orchestratorsData, isPending: orchestratorsPending } = useQuery({
    queryKey: keys.orchestrators(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/orchestrators`).then((r) => (Array.isArray(r.data) ? r.data : (r.data?.orchestrators ?? []))),
    enabled: !!wsId && !isGuest,
  })
  const { data: teamsData, isPending: teamsPending } = useQuery({
    queryKey: keys.teams(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/teams`).then((r) => (Array.isArray(r.data) ? r.data : (r.data?.teams ?? []))),
    enabled: !!wsId && !isGuest,
  })
  const listsLoading = agentsPending || orchestratorsPending || teamsPending

  const agents: AgentItem[] = useMemo(
    () => (Array.isArray(agentsData) ? agentsData : []),
    [agentsData],
  )
  const orchestrators: OrchestratorItem[] = useMemo(
    () => (Array.isArray(orchestratorsData) ? orchestratorsData : (orchestratorsData?.orchestrators ?? [])),
    [orchestratorsData],
  )
  const teams: TeamItem[] = useMemo(
    () => (Array.isArray(teamsData) ? teamsData : (teamsData?.teams ?? [])),
    [teamsData],
  )

  const list = kind === 'agent' ? agents : kind === 'orchestrator' ? orchestrators : teams
  const selected = list.find((t) => t.id === selectedId) ?? null

  // Deep links are entry points (/playground?type=agent&agentId=…,
  // ?type=orchestrator&orchestratorId=… or ?type=team&teamId=…), applied
  // when the lists first load and whenever the link itself changes
  // (e.g. "Open in Playground" from AgentDetail or Orchestrators).
  const paramKey = `${searchParams.get('type') ?? ''}:${searchParams.get('agentId') ?? searchParams.get('orchestratorId') ?? searchParams.get('teamId') ?? ''}`
  const appliedParamsRef = useRef<string | null>(null)
  useEffect(() => {
    if (!paramKey || paramKey === ':' || appliedParamsRef.current === paramKey) return
    const type = searchParams.get('type')
    const targetId = searchParams.get('agentId') ?? searchParams.get('orchestratorId') ?? searchParams.get('teamId')
    if (!targetId) return
    if (type === 'agent' && agents.some((a) => a.id === targetId)) {
      appliedParamsRef.current = paramKey
      setKind('agent')
      setSelectedId(targetId)
    } else if (type === 'orchestrator' && orchestrators.some((o) => o.id === targetId)) {
      appliedParamsRef.current = paramKey
      setKind('orchestrator')
      setSelectedId(targetId)
    } else if (type === 'team' && teams.some((t) => t.id === targetId)) {
      appliedParamsRef.current = paramKey
      setKind('team')
      setSelectedId(targetId)
    }
  }, [paramKey, searchParams, agents, orchestrators, teams])

  // Default selection: the first target of the current kind, once the
  // list loads. A deep link above wins when it names a real target.
  useEffect(() => {
    if (selectedId && list.some((t) => t.id === selectedId)) return
    if (list.length > 0) setSelectedId(list[0].id)
    else setSelectedId(null)
  }, [list, selectedId])

  // A new target means a new test: the inspector starts empty.
  useEffect(() => {
    setLiveEvents([])
    setRunId(null)
    setStatus(null)
    setUsage(null)
    setTrace(null)
    setTraceLoading(false)
    setTraceFailed(false)
  }, [kind, selectedId])

  // Switching kind tabs keeps the last-picked target of each kind:
  // the tab switch restores it, and only a kind never picked yet (or
  // whose pick no longer exists) falls back to the first item.
  const lastPickedRef = useRef<Partial<Record<PlaygroundKind, string>>>({})
  useEffect(() => {
    if (selectedId) lastPickedRef.current[kind] = selectedId
  }, [kind, selectedId])

  const selectionRef = useRef({ kind, selectedId })
  selectionRef.current = { kind, selectedId }

  const fetchTrace = useCallback(async (id: string) => {
    const sel = selectionRef.current
    if (!sel.selectedId) return
    setTraceLoading(true)
    setTraceFailed(false)
    try {
      const url = sel.kind === 'agent'
        ? `/workspaces/${wsId}/agents/${sel.selectedId}/runs/${id}`
        : sel.kind === 'orchestrator'
        ? `/workspaces/${wsId}/orchestrators/${sel.selectedId}/runs/${id}`
        : `/workspaces/${wsId}/teams/${sel.selectedId}/runs/${id}`
      const { data } = await api.get(url)
      setTrace(data as PublicRun)
    } catch {
      // The live events stay the record of the run, and the inspector
      // says the stored trace is missing instead of staying silent.
      setTraceFailed(true)
    }
    setTraceLoading(false)
  }, [wsId])

  const handleRunEvent = useCallback((ev: RunEvent) => {
    setLiveEvents((prev) => [...prev, ev])
    if (ev.type === 'run_started' && ev.run_id) {
      setRunId(ev.run_id)
      setStatus('running')
      setTrace(null)
      setTraceFailed(false)
      setUsage(null)
    } else if (ev.type === 'run_completed') {
      setStatus('completed')
      if (ev.usage) setUsage(normalizeUsage(ev.usage))
      if (ev.run_id) void fetchTrace(ev.run_id)
    } else if (ev.type === 'run_failed') {
      // A cancelled run is cancelled, not failed, and a failed run
      // spent real tokens before it ended: the event carries its
      // status and its usage now, so show both instead of a bare
      // failure with no numbers.
      setStatus(ev.status === 'cancelled' ? 'cancelled' : 'failed')
      if (ev.usage) setUsage(normalizeUsage(ev.usage))
      if (ev.run_id) void fetchTrace(ev.run_id)
    } else if (ev.type === 'run_paused') {
      setStatus('paused')
      // A paused run has a trace worth reading too: the steps so far
      // and the approval the run is waiting on.
      if (ev.run_id) void fetchTrace(ev.run_id)
    }
  }, [fetchTrace])

  // Approve / Reject for a paused run: one decision shared by the
  // chat bubble and the inspector, through the runs continue
  // endpoint (the same mechanism the agent runs API already had;
  // the team and orchestrator routers got it in this change too).
  const qc = useQueryClient()
  const decideMutation = useMutation({
    mutationFn: async ({ decision, runId, editedArgs }: { decision: 'approve' | 'reject' | 'edit'; runId: string; editedArgs?: Record<string, unknown> }) => {
      const sel = selectionRef.current
      if (!sel.selectedId) throw new Error('No target selected')
      const { data } = await api.post(
        buildRunContinuePath(sel.kind, wsId, sel.selectedId, runId),
        {
          decision,
          ...(decision === 'edit' ? { edited_args: editedArgs } : {}),
          // Bind the decision to the exact park on screen, so a
          // stale click cannot approve a later approval gate.
          ...(trace?.pending_approval?.approval_id
            ? { approval_id: trace.pending_approval.approval_id }
            : {}),
        },
      )
      return data as { status?: string; output?: string | null; error?: string | null; usage?: RunEvent['usage'] }
    },
    onSuccess: (data, { runId }) => {
      invalidateSpend(qc, wsId)
      const status = data?.status
      if (status === 'completed' || data?.output) {
        handleRunEvent({ type: 'run_completed', run_id: runId, status: status || 'completed', output: data.output ?? undefined, usage: data.usage })
      } else if (status === 'failed' || data?.error) {
        handleRunEvent({ type: 'run_failed', run_id: runId, status: status || 'failed', error: data.error ?? undefined, usage: data.usage })
      } else if (status === 'paused' || status === 'awaiting_approval') {
        // A second approval gate: still paused, fetch the new trace.
        setStatus('paused')
        void fetchTrace(runId)
      } else if (status === 'running') {
        // The orchestrator continue endpoint answers 202 and resumes
        // in the background: the decision was accepted, the run is
        // going again, and the run stream carries the outcome. Show
        // running, not paused, and no failure toast.
        setStatus('running')
      }
    },
    onError: (err: unknown) => toast.error('Approval failed', apiErrorMessage(err)),
  })

  // Shared with the chat bubble: the bubble awaits the result so it
  // can show the resumed answer; the inspector just fires it.
  const handleRunDecision = useCallback(
    async (decision: 'approve' | 'reject' | 'edit', runId: string, editedArgs?: Record<string, unknown>) =>
      decideMutation.mutateAsync({ decision, runId, editedArgs }),
    [decideMutation],
  )

  const pickKind = (next: PlaygroundKind) => {
    setKind(next)
    setSelectedId(lastPickedRef.current[next] ?? null)
  }

  if (isGuest) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Playground"
          subtitle="Test an agent or a super-agent live, and watch every tool call, token, and cost as it runs."
        />
        <EmptyState
          icon={<LogInIcon size={28} className="text-surface-500" />}
          title="Sign in to test your agents"
          description="The playground runs your own agents, orchestrators, and teams against your provider keys, so it needs a signed-in account. Guests can try the demo agents in the Gallery instead."
          action={
            <div className="flex items-center gap-2 justify-center">
              <Link to="/login" className="btn-primary">Sign in</Link>
              <Link to="/gallery" className="btn-secondary">Browse the Gallery</Link>
            </div>
          }
        />
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <PageHeader
        title="Playground"
        subtitle="Test an agent, an orchestrator, or a super-agent live: chat with it and watch every tool call, token, and cost as it runs."
      />

      {/* Selector: what to test. Lists come from the live workspace
          queries, never hardcoded. An orchestrator runs its members by
          strategy (supervisor, sequential, parallel); a team only
          supervises through one supervisor. */}
      <div className="glass-panel p-4 space-y-3">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex-1 min-w-[260px]">
            <TabBar
              tabs={[
                { id: 'agent', label: 'Agent', icon: BotIcon },
                { id: 'orchestrator', label: 'Orchestrator', icon: GitBranchIcon },
                { id: 'team', label: 'Super-agent (Team)', icon: UsersIcon },
              ]}
              active={kind}
              onChange={pickKind}
              ariaLabel="What to test"
            />
          </div>
          <select
            value={selected?.id ?? ''}
            onChange={(e) => setSelectedId(e.target.value || null)}
            aria-label={kind === 'agent' ? 'Agent to test' : kind === 'orchestrator' ? 'Orchestrator to test' : 'Team to test'}
            disabled={list.length === 0}
            className="select-field flex-1 min-w-[180px] disabled:opacity-50"
          >
            {list.length === 0 && <option value="">{listsLoading ? 'Loading…' : 'None yet'}</option>}
            {list.map((t) => (
              <option key={t.id} value={t.id}>{t.name}</option>
            ))}
          </select>
        </div>
        <p className="text-xs text-surface-500">
          {kind === 'agent'
            ? 'One agent, its tools, and its provider. Pick a different agent to test another one.'
            : kind === 'orchestrator'
            ? 'One orchestrator and its members, run by its strategy: supervisor delegates, sequential runs in order, parallel runs all at once.'
            : 'A super-agent team: the supervisor orchestrates its member agents by delegating to them. A team only supervises; an orchestrator runs all three strategies.'}
        </p>
      </div>

      {listsLoading ? (
        <p className="text-sm text-surface-500 py-8 text-center">Loading your agents, orchestrators, and teams…</p>
      ) : list.length === 0 ? (
        <EmptyState
          icon={kind === 'agent'
            ? <BotIcon size={28} className="text-surface-500" />
            : kind === 'orchestrator'
            ? <GitBranchIcon size={28} className="text-surface-500" />
            : <UsersIcon size={28} className="text-surface-500" />}
          title={kind === 'agent' ? 'No agents yet' : kind === 'orchestrator' ? 'No orchestrators yet' : 'No teams yet'}
          description={kind === 'agent'
            ? 'Create an agent first, then come back here to test it live.'
            : kind === 'orchestrator'
            ? 'Create an orchestrator first, then come back here to test how it runs its members.'
            : 'No teams in this workspace. Create an orchestrator first, then come back here to test how its supervisor delegates.'}
          action={
            <Link to={kind === 'agent' ? '/agents?new=1' : '/orchestrators'} className="btn-primary">
              {kind === 'agent' ? 'Create an agent' : 'Create an orchestrator'}
            </Link>
          }
        />
      ) : selected ? (
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_380px] items-start">
          <ChatInterface
            key={`${kind}-${selected.id}`}
            workspaceId={wsId}
            agentId={kind === 'agent' ? selected.id : undefined}
            orchestratorId={kind === 'orchestrator' ? selected.id : undefined}
            teamId={kind === 'team' ? selected.id : undefined}
            onRunEvent={handleRunEvent}
            onRunDecision={handleRunDecision}
            runStatus={status}
            agentStatus={kind === 'agent' ? (selected as AgentItem).status : undefined}
            showProviderSelector={false}
            title={selected.name}
            height="560px"
          />
          <RunInspector
            runId={runId}
            status={status}
            usage={usage}
            liveEvents={liveEvents}
            trace={trace}
            traceLoading={traceLoading}
            traceFailed={traceFailed}
            targetLabel={selected.name}
            onDecision={(decision, editedArgs) => { if (runId) void handleRunDecision(decision, runId, editedArgs) }}
            decisionPending={decideMutation.isPending}
            onSaveSkill={kind === 'agent' && !isGuest ? async () => {
              if (!runId) return
              try {
                const skill = await api.post(`/workspaces/${wsId}/skills/from-run`, { run_id: runId }).then((r) => r.data)
                toast.success('Skill saved', `"${skill?.name || 'Skill'}" is on the Agents page, ready to reuse.`)
              } catch (err) {
                toast.error('Could not save skill', apiErrorMessage(err))
                throw err
              }
            } : undefined}
            onOutcome={async (outcome, note) => {
              if (!runId) return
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
      ) : null}

      <p className="text-xs text-surface-500 flex items-center gap-1.5">
        <PlayIcon size={12} />
        Runs here use the same runs API and trace store as the Dashboard and Telemetry, so the numbers agree everywhere.
      </p>
    </div>
  )
}
