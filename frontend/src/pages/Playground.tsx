import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useIsGuest } from '@/utils/guest'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import ChatInterface, { type RunEvent } from '@/components/ChatInterface'
import RunInspector, { type RunUsage } from '@/components/RunInspector'
import type { PublicRun } from '@/components/RunList'
import { cn } from '@/utils/cn'
import { BotIcon, GitBranchIcon, LogInIcon, PlayIcon, UsersIcon } from '@/components/Icons'
import { keys } from '@/api/keys'

type PlaygroundKind = 'agent' | 'orchestrator' | 'team'

interface AgentItem {
  id: string
  name: string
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

  const { data: agentsData, isPending: agentsPending } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const { data: orchestratorsData, isPending: orchestratorsPending } = useQuery({
    queryKey: keys.orchestrators(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/orchestrators`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })
  const { data: teamsData, isPending: teamsPending } = useQuery({
    queryKey: keys.teams(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/teams`).then((r) => r.data),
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
  }, [kind, selectedId])

  const selectionRef = useRef({ kind, selectedId })
  selectionRef.current = { kind, selectedId }

  const fetchTrace = useCallback(async (id: string) => {
    const sel = selectionRef.current
    if (!sel.selectedId) return
    setTraceLoading(true)
    try {
      const url = sel.kind === 'agent'
        ? `/workspaces/${wsId}/agents/${sel.selectedId}/runs/${id}`
        : sel.kind === 'orchestrator'
        ? `/workspaces/${wsId}/orchestrators/${sel.selectedId}/runs/${id}`
        : `/workspaces/${wsId}/teams/${sel.selectedId}/runs/${id}`
      const { data } = await api.get(url)
      setTrace(data as PublicRun)
    } catch {
      // The live events stay the record of the run when the trace
      // fetch fails; the inspector shows what streamed, not an error.
    }
    setTraceLoading(false)
  }, [wsId])

  const handleRunEvent = useCallback((ev: RunEvent) => {
    setLiveEvents((prev) => [...prev, ev])
    if (ev.type === 'run_started' && ev.run_id) {
      setRunId(ev.run_id)
      setStatus('running')
      setTrace(null)
      setUsage(null)
    } else if (ev.type === 'run_completed') {
      setStatus('completed')
      if (ev.usage) setUsage(normalizeUsage(ev.usage))
      if (ev.run_id) void fetchTrace(ev.run_id)
    } else if (ev.type === 'run_failed') {
      setStatus('failed')
      if (ev.run_id) void fetchTrace(ev.run_id)
    } else if (ev.type === 'run_paused') {
      setStatus('paused')
    }
  }, [fetchTrace])

  const pickKind = (next: PlaygroundKind) => {
    setKind(next)
    setSelectedId(null)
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
          <div className="flex rounded-xl border border-surface-700/40 overflow-hidden" role="tablist" aria-label="What to test">
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'agent'}
              onClick={() => pickKind('agent')}
              className={cn(
                'px-4 py-2 text-sm font-medium transition-colors',
                kind === 'agent' ? 'bg-primary-500 text-[#111111]' : 'text-surface-300 hover:bg-surface-800',
              )}
            >
              Agent
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'orchestrator'}
              onClick={() => pickKind('orchestrator')}
              className={cn(
                'px-4 py-2 text-sm font-medium transition-colors',
                kind === 'orchestrator' ? 'bg-primary-500 text-[#111111]' : 'text-surface-300 hover:bg-surface-800',
              )}
            >
              Orchestrator
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'team'}
              onClick={() => pickKind('team')}
              className={cn(
                'px-4 py-2 text-sm font-medium transition-colors',
                kind === 'team' ? 'bg-primary-500 text-[#111111]' : 'text-surface-300 hover:bg-surface-800',
              )}
            >
              Super-agent (Team)
            </button>
          </div>
          <select
            value={selected?.id ?? ''}
            onChange={(e) => setSelectedId(e.target.value || null)}
            aria-label={kind === 'agent' ? 'Agent to test' : kind === 'orchestrator' ? 'Orchestrator to test' : 'Team to test'}
            disabled={list.length === 0}
            className="flex-1 min-w-[180px] h-10 bg-surface-900/70 border border-surface-700/30 rounded-xl px-3 text-sm text-surface-100 focus:outline-none focus:border-primary-500/50 disabled:opacity-50"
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
            : 'Create a super-agent team first, then come back here to test how the supervisor delegates.'}
          action={
            <Link to={kind === 'agent' ? '/agents?new=1' : kind === 'orchestrator' ? '/orchestrators' : '/teams'} className="btn-primary">
              {kind === 'agent' ? 'Create an agent' : kind === 'orchestrator' ? 'Create an orchestrator' : 'Create a team'}
            </Link>
          }
        />
      ) : selected ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px] items-start">
          <ChatInterface
            key={`${kind}-${selected.id}`}
            workspaceId={wsId}
            agentId={kind === 'agent' ? selected.id : undefined}
            orchestratorId={kind === 'orchestrator' ? selected.id : undefined}
            teamId={kind === 'team' ? selected.id : undefined}
            onRunEvent={handleRunEvent}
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
            targetLabel={selected.name}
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
