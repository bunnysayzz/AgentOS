import { useEffect, useMemo, useState } from 'react'
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ActivityIcon, ArrowLeftIcon, BotIcon, EditIcon, GlobeIcon, MessageSquareIcon,
  PauseIcon, PlayIcon, RefreshCwIcon, RocketIcon, StopIcon, WrenchIcon, KeyIcon,
  Trash2Icon, CheckIcon, XIcon, PlusIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { fetchOrchestrators, type ListOrchestrator } from '@/services/graphql'
import { apiErrorMessage, apiErrorDetail, AgentConfig, AgentExecution, PromptVersion, SecretSummary } from '@/types/api'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import DemoChat from '@/components/DemoChat'
import CreateModal from '@/components/CreateModal'
import { type DemoAgent } from '@/services/demo'
import ChatInterface from '@/components/ChatInterface'
import TabBar, { type TabItem } from '@/components/TabBar'
import RunSchedules from '@/components/RunSchedules'
import AgentImprovements from '@/components/AgentImprovements'
import { AgentHistoryCompare } from '@/components/AgentSkills'
import RunList, { type PublicRun } from '@/components/RunList'
import GovernancePanel from '@/components/GovernancePanel'
import { postRunOutcome } from '@/api/runOutcome'
import DraftReview from '@/components/DraftReview'
import { toast } from '@/stores/toastStore'
import { deletedWithUndo } from '@/utils/trash'
import { confirm } from '@/stores/confirmStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { formatCostUsd } from '../utils/cost'

interface Agent {
  id: string; name: string; description?: string; system_prompt?: string;
  prompt_id?: string | null; prompt_version?: number | null; prompt_label?: string | null;
  status: string; model_name: string; model_provider?: string;
  tool_ids?: string[]; config?: AgentConfig; created_at: string;
  published?: boolean; published_at?: string | null; clone_warnings?: string[]
  version?: number; config_history?: import('@/components/AgentSkills').AgentConfigHistoryEntry[]
}

interface Tool {
  id: string; name: string; slug: string; tool_type: string; description?: string
}

type AgentTab = 'chat' | 'executions' | 'tools' | 'publish'

const AGENT_DETAIL_TABS: TabItem<AgentTab>[] = [
  { id: 'chat', label: 'Chat', icon: MessageSquareIcon },
  { id: 'executions', label: 'Executions', icon: ActivityIcon },
  { id: 'tools', label: 'Tools & Secrets', icon: WrenchIcon },
  { id: 'publish', label: 'Publish', icon: GlobeIcon },
]

const VALID_TABS: AgentTab[] = ['chat', 'executions', 'tools', 'publish']

// Same memory choices as the create form: workspace memory is the
// default for new agents, and the edit form below is how an older
// agent gets it turned on later.
const MEMORY_OPTIONS = [
  { value: 'off', label: 'Off - no memory', desc: 'Each chat starts fresh.' },
  { value: 'workspace', label: 'Workspace memory', desc: 'Shared across sessions in this workspace.' },
  { value: 'session', label: 'Session memory', desc: 'Remembered within one chat session.' },
]

export default function AgentDetail() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Agents" description="Select a workspace to view agents" wsId={wsId}>
      {(wsId) => <AgentDetailContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function AgentDetailContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const isGuest = useIsGuest()
  const { canAdmin, canWrite } = useWorkspaceRole(wsId)
  const [chatAgent, setChatAgent] = useState<DemoAgent | null>(null)
  const [showEdit, setShowEdit] = useState(false)
  const [deleteStarted, setDeleteStarted] = useState(false)
  const [editForm, setEditForm] = useState({ name: '', description: '', model_name: '', system_prompt: '', memory_mode: 'off', prompt_version: '', prompt_label: '', knowledge_enabled: false, envelope_enabled: false, envelope_downgrade_at_pct: '', envelope_fallback_model: '', envelope_fallback_provider: '', envelope_partial_at_cap: false, output_schema_text: '', output_max_retries: '2', output_schema_error: '' })
  const { id: agentId, workspaceId: paramWsId } = useParams<{ id?: string; workspaceId?: string }>()
  const [searchParams, setSearchParams] = useSearchParams()
  const tabParam = searchParams.get('tab')
  const requestedTab: AgentTab = VALID_TABS.includes(tabParam as AgentTab)
    ? (tabParam as AgentTab)
    : 'chat'
  const agentDetailTab: AgentTab = isGuest && requestedTab === 'publish' ? 'chat' : requestedTab
  const visibleTabs = useMemo(() => (isGuest ? AGENT_DETAIL_TABS.filter((t) => t.id !== 'publish') : AGENT_DETAIL_TABS), [isGuest])
  const setAgentDetailTab = (tab: AgentTab) => {
    setSearchParams(tab === 'chat' ? {} : { tab }, { replace: true })
  }
  const backPath = paramWsId ? `/workspaces/${paramWsId}/agents` : '/agents'

  const { data: agents, isLoading: agentsLoading } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })

  // Orchestrator membership: an agent page that never names its
  // orchestrators hides where the agent actually runs. Same cache
  // key as the Orchestrators page, so this is usually a cache hit,
  // not a second fetch.
  const { data: orchestratorsData } = useQuery({
    queryKey: keys.orchestrators(wsId),
    queryFn: () => fetchOrchestrators({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  const { data: executions, isLoading: executionsLoading, refetch: refetchExecutions } = useQuery({
    queryKey: keys.agentExecutions(agentId),
    queryFn: () => api.get<AgentExecution[]>(`/workspaces/${wsId}/agents/${agentId}/executions`).then((r) => r.data),
    enabled: !!agentId && !!wsId,
    // A chat run lands here without anything invalidating this
    // cache (ChatInterface does not), and the global 60s staleTime
    // then served the pre-chat empty list as "No runs yet" (#523).
    // Executions are cheap and must read current: never stale.
    staleTime: 0,
    refetchOnMount: 'always',
    // Poll while any execution is still in flight so the background engine's
    // result (output/tokens/status) shows up automatically. 5s interval
    // (was 2s) - still live for run feedback, far gentler on the API.
    refetchInterval: (query) => {
      const rows: AgentExecution[] = query.state.data || []
      return rows.some((e) => ['pending', 'running', 'paused', 'awaiting_approval'].includes(e.status)) ? 5000 : false
    },
  })

  // ── Runs from the external runs API (manual, schedule, API) ──
  const { data: agentRunsData, isLoading: agentRunsLoading, refetch: refetchAgentRuns } = useQuery({
    queryKey: keys.agentRuns(wsId, agentId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/${agentId}/runs`).then((r) => r.data),
    enabled: !!agentId && !!wsId && agentDetailTab === 'executions',
    staleTime: 0,
    refetchOnMount: 'always',
  })
  // Opening the Executions tab is the moment the list must be
  // current, including a chat run that finished seconds ago on the
  // Chat tab of this same page: the component never remounts on a
  // tab switch, so refetch explicitly instead of trusting cache age.
  useEffect(() => {
    if (agentDetailTab !== 'executions' || !agentId || !wsId) return
    void refetchExecutions()
    void refetchAgentRuns()
    // refetch identities are stable per query; tab/agent/workspace
    // are the triggers.
  }, [agentDetailTab, agentId, wsId])
  const agentRuns: PublicRun[] = Array.isArray(agentRunsData?.runs) ? agentRunsData.runs : []

  // ── Available tools for binding ──
  // Registered workspace tools only. MCP tools live on the Tools page:
  // an MCP tool is bound to an agent by first saving it there as a
  // workspace tool (ToolForm, MCP kind), then picking it here. The one
  // exception is an MCP tool already bound to this agent: it stays
  // listed under Assigned so it can be removed.
  const { data: availableTools } = useQuery({
    queryKey: keys.tools(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/tools`).then((r) => r.data),
    enabled: !!wsId,
  })
  const { data: availableMcpTools } = useQuery({
    queryKey: keys.mcpTools(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/mcp-tools`).then((r) => r.data),
    enabled: !!wsId,
  })

  // ── Available secrets for injection ──
  const { data: availableSecrets } = useQuery({
    queryKey: keys.secrets(wsId),
    queryFn: () => api.get<SecretSummary[]>(`/workspaces/${wsId}/secrets/`).then((r) => r.data),
    enabled: !!wsId,
  })

  // ── Gallery publish / unpublish ──
  const { mutate: togglePublish } = useMutation({
    mutationFn: ({ id, publish }: { id: string; publish: boolean }) =>
      (publish ? api.post : api.delete)(`/workspaces/${wsId}/agents/${id}/publish`).then((r) => r.data),
    onSuccess: (_data, { publish }) => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.gallery })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      toast.success('Gallery updated', publish
        ? 'The agent was published to the community gallery.'
        : 'The agent was removed from the community gallery.')
    },
    onError: (err: unknown) =>
      toast.error('Could not update gallery', apiErrorMessage(err, 'Failed to update the gallery.')),
  })

  const [executeError, setExecuteError] = useState<string | null>(null)

  const { mutate: execute } = useMutation({
    mutationFn: (id: string) => api.post(`/workspaces/${wsId}/agents/${id}/execute`).then((r) => r.data),
    onSuccess: () => { qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }); invalidateSpend(qc, wsId); setExecuteError(null) },
    onError: (err: unknown) => setExecuteError(apiErrorMessage(err, 'Failed to execute agent')),
  })

  const execMutations = {
    start: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/agents/${agentId}/executions/${id}/start`).then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }) }),
    pause: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/agents/${agentId}/executions/${id}/pause`).then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }) }),
    resume: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/agents/${agentId}/executions/${id}/resume`).then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }) }),
    cancel: useMutation({ mutationFn: (id: string) => api.post(`/workspaces/${wsId}/agents/${agentId}/executions/${id}/cancel`).then((r) => r.data), onSuccess: () => qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }) }),
  }

  // ── Edit name / description / model / system prompt / memory ──
  // Same fields as the create form, prefilled from the loaded agent.
  // The memory mode lives here so an agent created with memory off
  // can get it turned on later without starting over.
  const { mutate: updateAgent, isPending: updating } = useMutation({
    mutationFn: (d: typeof editForm) => {
      let outputSchema: Record<string, unknown> | null = null
      const schemaText = d.output_schema_text.trim()
      if (schemaText) {
        let parsed: unknown
        try {
          parsed = JSON.parse(schemaText)
        } catch {
          throw new Error('Output schema must be valid JSON.')
        }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('Output schema must be a JSON object.')
        }
        outputSchema = parsed as Record<string, unknown>
      }
      const retries = Number(d.output_max_retries)
      if (!Number.isInteger(retries) || retries < 0 || retries > 5) {
        throw new Error('Output retries must be a whole number from 0 to 5.')
      }
      return api.patch(`/workspaces/${wsId}/agents/${agentId}`, {
        name: d.name,
        description: d.description,
        system_prompt: d.system_prompt,
        model_name: d.model_name,
        // '' = follow the prompt's latest version; a number pins it.
        prompt_version: d.prompt_version ? Number(d.prompt_version) : null,
        prompt_label: d.prompt_label || null,
        config: {
          ...agent?.config,
          memory_mode: d.memory_mode,
          memory_enabled: d.memory_mode !== 'off',
          knowledge_enabled: d.knowledge_enabled,
          // Only write guardrails once a schema is set, or to clear
          // an existing one. Untouched agents keep config as is.
          ...(outputSchema || agent?.config?.guardrails
            ? {
                guardrails: {
                  ...(agent?.config?.guardrails ?? {}),
                  output_schema: outputSchema,
                  output_max_retries: retries,
                },
              }
            : {}),
          // Only write the envelope once it is on, or to turn an
          // existing one off. Untouched agents keep their config as is.
          ...(d.envelope_enabled || agent?.config?.budget_envelope
            ? {
                budget_envelope: {
                  enabled: d.envelope_enabled,
                  downgrade_at_pct: d.envelope_downgrade_at_pct ? Number(d.envelope_downgrade_at_pct) : null,
                  fallback_model: d.envelope_fallback_model.trim() || null,
                  fallback_provider: d.envelope_fallback_provider.trim() || null,
                  partial_at_cap: d.envelope_partial_at_cap,
                },
              }
            : {}),
        },
      }).then((r) => r.data)
    },
    onSuccess: (data: Partial<Agent> | null) => {
      // Replace the cached agent from the response before closing,
      // so the header and form never show the pre-edit values while
      // the refetch is in flight (#455).
      if (data && typeof data === 'object') {
        qc.setQueryData<Agent[]>(keys.agents(wsId), (old) =>
          (Array.isArray(old) ? old : []).map((a) =>
            a.id === agentId ? { ...a, ...data, id: a.id } : a,
          ),
        )
      }
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      setShowEdit(false)
      toast.success('Agent updated', 'Your changes are saved.')
    },
    onError: (err: unknown) => toast.error('Could not update agent', apiErrorMessage(err)),
  })

  // ── Tool binding mutation ──
  // One tool per call, as an add/remove op, not a full tool_ids list
  // built from the render: two quick clicks used to build both
  // PATCHes from the same stale render, so the second assign
  // overwrote the first and one tool was lost. The payload is now
  // derived from the live cache inside mutationFn (which runs after
  // the optimistic update below), and the cache updates at once so
  // the Assigned count moves with the click instead of waiting for
  // the refetch. Same optimistic pattern as PR #218 / #243.
  const { mutate: updateAgentTools } = useMutation({
    mutationFn: ({ agentId: id, addToolId, removeToolId }: { agentId: string; addToolId?: string; removeToolId?: string }) => {
      const cached = qc.getQueryData<Agent[]>(keys.agents(wsId))
      const current = cached?.find((a) => a.id === id)?.tool_ids ?? agentToolIds
      let next = [...current]
      if (addToolId && !next.includes(addToolId)) next.push(addToolId)
      if (removeToolId) next = next.filter((t) => t !== removeToolId)
      return api.patch(`/workspaces/${wsId}/agents/${id}`, { tool_ids: next }).then((r) => r.data)
    },
    onMutate: async ({ agentId: id, addToolId, removeToolId }) => {
      await qc.cancelQueries({ queryKey: keys.agents(wsId) })
      const previous = qc.getQueryData<Agent[]>(keys.agents(wsId))
      qc.setQueryData<Agent[]>(keys.agents(wsId), (old) =>
        (old ?? []).map((a) => {
          if (a.id !== id) return a
          let next = [...(a.tool_ids ?? [])]
          if (addToolId && !next.includes(addToolId)) next.push(addToolId)
          if (removeToolId) next = next.filter((t) => t !== removeToolId)
          return { ...a, tool_ids: next }
        }),
      )
      return { previous }
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.previous) qc.setQueryData(keys.agents(wsId), ctx.previous)
      toast.error('Failed to update tools', apiErrorDetail(err))
    },
    onSuccess: () => { toast.success('Tools updated', 'Agent tools have been updated.') },
    onSettled: () => { qc.invalidateQueries({ queryKey: keys.agents(wsId) }) },
  })

  // ── Secret injection is gone: secrets work by {{secrets.NAME}} refs
  // in tool auth and agent instructions, resolved server-side at run
  // time. Nothing on the backend ever read the injected_secrets list
  // stored here (only the clone path popped it), so removing the
  // inject button changes no run behavior. What is left is a read-only
  // view of refs an agent already carries, with a remove button to
  // clean them up.
  const { mutate: removeInjectedSecret } = useMutation({
    mutationFn: ({ agentId: id, secret_id }: { agentId: string; secret_id: string }) => {
      const agent = list.find((a) => a.id === id)
      const injectedSecrets = agent?.config?.injected_secrets || []
      return api.patch(`/workspaces/${wsId}/agents/${id}`, {
        config: { ...agent?.config, injected_secrets: injectedSecrets.filter((s: string) => s !== secret_id) }
      }).then((r) => r.data)
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: keys.agents(wsId) }); toast.success('Secret removed', 'Secret has been removed from the agent.') },
  })

  // ── Activate / pause ──
  // Create writes status draft and draft-publish deliberately never
  // touches status, so without this control a UI-created agent could
  // never run. PATCH status is the existing endpoint; the cache
  // updates at once so the chip and the chat banner move with the
  // click, and rolls back if the server refuses.
  const { mutate: setAgentStatus, isPending: settingStatus } = useMutation({
    mutationFn: (status: 'active' | 'paused') =>
      api.patch(`/workspaces/${wsId}/agents/${agentId}`, { status }).then((r) => r.data),
    onMutate: async (status) => {
      await qc.cancelQueries({ queryKey: keys.agents(wsId) })
      const previous = qc.getQueryData<Agent[]>(keys.agents(wsId))
      qc.setQueryData<Agent[]>(keys.agents(wsId), (old) =>
        (old ?? []).map((a) => (a.id === agentId ? { ...a, status } : a)),
      )
      return { previous }
    },
    onError: (err, _status, ctx) => {
      if (ctx?.previous) qc.setQueryData(keys.agents(wsId), ctx.previous)
      toast.error('Could not change agent status', apiErrorMessage(err))
    },
    onSuccess: (_data, status) => {
      toast.success(
        status === 'active' ? 'Agent activated' : 'Agent paused',
        status === 'active'
          ? 'It can run now: chat, execute and schedules will work.'
          : 'It will not run until you activate it again.',
      )
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
    },
  })

  // ── Delete this agent ──
  // The backend endpoint existed all along; the page just never
  // called it, so the header showed Edit and no Delete. Same
  // confirm-then-delete as the Tools page, Admin only. The delete
  // answers which workflows are left with orphaned nodes, and the
  // toast names them.
  const { mutate: deleteAgent, isPending: deleting } = useMutation({
    mutationFn: () => api.delete(`/workspaces/${wsId}/agents/${agentId}`).then((r) => r.data),
    // Same optimistic removal as the list page: drop the row from
    // the shared agents cache at once, so a back navigation never
    // shows the deleted agent while the refetch is in flight.
    onMutate: async () => {
      // The optimistic removal below takes this agent out of the
      // cache while this page is still mounted, which used to flash
      // "Agent not found" until the success navigation landed. The
      // flag lets the not-found branch show a deleting state instead.
      setDeleteStarted(true)
      await qc.cancelQueries({ queryKey: keys.agents(wsId) })
      const previous = qc.getQueryData<Agent[]>(keys.agents(wsId))
      qc.setQueryData<Agent[]>(keys.agents(wsId), (old) =>
        (old ?? []).filter((a) => a.id !== agentId),
      )
      return { previous }
    },
    onError: (err, _vars, ctx) => {
      setDeleteStarted(false)
      if (ctx?.previous) qc.setQueryData(keys.agents(wsId), ctx.previous)
      toast.error('Could not delete agent', apiErrorMessage(err))
    },
    onSuccess: (data) => {
      const affected = (data?.affected_workflows ?? []) as { name: string }[]
      deletedWithUndo({
        workspaceId: wsId, type: 'agent', id: String(agentId),
        title: 'Agent moved to trash',
        message: affected.length > 0
          ? `Its nodes in ${affected.map((w) => `"${w.name}"`).join(', ')} are now orphaned - rebind or delete them on the canvas. Restore it from Trash any time.`
          : 'Restore it from Trash any time.',
        onRestored: () => {
          qc.invalidateQueries({ queryKey: keys.agents(wsId) })
          qc.invalidateQueries({ queryKey: keys.trash(wsId) })
        },
      })
      navigate(backPath)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
    },
  })

  const list: Agent[] = Array.isArray(agents) ? agents : []
  const execList: AgentExecution[] = Array.isArray(executions) ? executions : []

  // ── Prompt versions for the edit form: pinning lives here, not in
  // the create form. Loaded only while editing a prompt-bound agent.
  const editTarget = list.find((a) => a.id === agentId)
  const { data: editPromptVersionsData } = useQuery({
    queryKey: keys.promptVersions(editTarget?.prompt_id ?? null),
    queryFn: () =>
      api.get<PromptVersion[]>(`/prompts/${editTarget!.prompt_id}/versions`).then((r) => r.data),
    enabled: showEdit && !!editTarget?.prompt_id,
    staleTime: 5 * 60_000,
  })
  const editPromptVersions: PromptVersion[] = Array.isArray(editPromptVersionsData)
    ? [...editPromptVersionsData].sort((a, b) => (b.version ?? 0) - (a.version ?? 0))
    : []
  const toolsList: Tool[] = [
    ...(Array.isArray(availableTools) ? availableTools : []),
    // Already-bound MCP tools only, so they can be unassigned. Fresh
    // MCP bindings go through the Tools page.
    ...(Array.isArray(availableMcpTools) ? availableMcpTools : []).filter((t: Tool) =>
      (list.find((a) => a.id === agentId)?.tool_ids || []).includes(t.id),
    ),
  ]
  const secretsList: SecretSummary[] = Array.isArray(availableSecrets) ? availableSecrets : []


  if (agentsLoading) {
    return (
      <div className="space-y-6">
        <div className="h-5 w-32 bg-surface-800 rounded animate-pulse" />
        <div className="h-8 w-64 bg-surface-800 rounded animate-pulse" />
        <div className="glass-panel p-6 animate-pulse"><div className="h-64 bg-surface-800/60 rounded-xl" /></div>
      </div>
    )
  }

  const agent = list.find((a) => a.id === agentId)
  // The literal path /agents/new is a create entry point, not an agent
  // id: the route table redirects it before this page mounts, but a
  // stale link or a future route change must never render "Agent not
  // found" for it. Send it to the create form instead.
  if (agentId === 'new') {
    return <Navigate to={paramWsId ? `/workspaces/${paramWsId}/agents?new=1` : '/agents?new=1'} replace />
  }
  // Which orchestrators this agent belongs to, as supervisor or as
  // a member. Nothing renders when the agent is in none.
  const memberships: { orchestrator: ListOrchestrator; role: 'supervisor' | 'member' }[] = (orchestratorsData ?? [])
    .filter((o) => o.supervisor_agent_id === agentId || o.members.some((m) => m.agent_id === agentId))
    .map((o) => ({
      orchestrator: o,
      role: o.supervisor_agent_id === agentId ? 'supervisor' : 'member',
    }))
  if (!agent) {
    // Mid-delete the agent is already out of the cache but the
    // navigation has not landed yet: that is not a missing agent.
    if (deleteStarted || deleting) {
      return <p className="text-surface-400">Deleting agent...</p>
    }
    return (
      <div className="space-y-4">
        <button onClick={() => navigate(backPath)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors">
          <ArrowLeftIcon size={14} />Back to agents
        </button>
        <div className="glass-panel p-6 space-y-3">
          <p className="font-medium text-surface-200">Agent not found in this workspace.</p>
          <p className="text-sm text-surface-400">
            This link may point at an agent that was deleted, or at a demo
            agent from before the demo was reseeded (demo agent ids change
            on reseed). Pick a current agent from the list instead.
          </p>
          <div className="flex flex-wrap gap-2">
            <Link to={backPath} className="btn-primary">Browse agents</Link>
            <Link to="/" className="btn-secondary">Go to dashboard</Link>
          </div>
        </div>
      </div>
    )
  }

  const agentToolIds = agent.tool_ids || []
  const assignedTools = toolsList.filter((t) => agentToolIds.includes(t.id))
  const unassignedTools = toolsList.filter((t) => !agentToolIds.includes(t.id))

  const injectedSecretIds: string[] = agent.config?.injected_secrets || []
  const injectedSecrets = secretsList.filter((s) => injectedSecretIds.includes(s.id))

  const memoryMode: string = agent.config?.memory_mode || 'off'

  return (
    <div className="space-y-6">
      <button onClick={() => navigate(backPath)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors">
        <ArrowLeftIcon size={14} />Back to agents
      </button>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-[32px] font-extrabold">{agent.name}</h1>
          <p className="text-surface-400 text-sm mt-1">{agent.description || 'No description'}</p>
        </div>
        <div className="flex items-center gap-2 flex-wrap justify-end">
          <span className={cn('chip', agent.status === 'active' ? 'text-emerald-400 bg-emerald-500/10' : 'text-surface-400')}>{agent.status}</span>
          {agent.model_provider && <span className="chip">{agent.model_provider}</span>}
          <span className="chip">{agent.model_name}</span>
          <span className="chip">memory: {memoryMode}</span>
          {agent.config?.guardrails?.output_schema && (
            <span className="chip" data-testid="output-schema-chip" title="Final answers must match this JSON schema">
              output schema on
            </span>
          )}
          {agent.prompt_id && <span className="chip" title="Runs the bound prompt version, not the raw system prompt text">Prompt · {agent.prompt_version != null ? `v${agent.prompt_version}` : 'latest'}</span>}
          {canWrite && !isGuest && (
            <button
              type="button"
              disabled={settingStatus}
              onClick={() => setAgentStatus(agent.status === 'active' ? 'paused' : 'active')}
              className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3"
            >
              {agent.status === 'active'
                ? <><PauseIcon size={14} className="h-3.5 w-3.5 flex-none" /><span className="whitespace-nowrap">Pause</span></>
                : <><PlayIcon size={14} className="h-3.5 w-3.5 flex-none" /><span className="whitespace-nowrap">Activate</span></>}
            </button>
          )}
          {!isGuest && (
            <button
              type="button"
              onClick={() => {
                setEditForm({
                  name: agent.name,
                  description: agent.description ?? '',
                  model_name: agent.model_name,
                  system_prompt: agent.system_prompt ?? '',
                  memory_mode: agent.config?.memory_mode || 'off',
                  prompt_version: agent.prompt_version ? String(agent.prompt_version) : '',
                  prompt_label: agent.prompt_label ?? '',
                  knowledge_enabled: agent.config?.knowledge_enabled === true,
                  envelope_enabled: agent.config?.budget_envelope?.enabled === true,
                  envelope_downgrade_at_pct: agent.config?.budget_envelope?.downgrade_at_pct != null ? String(agent.config.budget_envelope.downgrade_at_pct) : '',
                  envelope_fallback_model: agent.config?.budget_envelope?.fallback_model ?? '',
                  envelope_fallback_provider: agent.config?.budget_envelope?.fallback_provider ?? '',
                  envelope_partial_at_cap: agent.config?.budget_envelope?.partial_at_cap === true,
                  output_schema_text: agent.config?.guardrails?.output_schema
                    ? JSON.stringify(agent.config.guardrails.output_schema, null, 2)
                    : '',
                  output_max_retries: String(agent.config?.guardrails?.output_max_retries ?? 2),
                  output_schema_error: '',
                })
                setShowEdit(true)
              }}
              className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3"
            >
              <EditIcon size={14} /> Edit
            </button>
          )}
          {!isGuest && canAdmin && (
            <button
              type="button"
              disabled={deleting}
              onClick={() => confirm.danger('Delete agent?', `Delete "${agent.name}"? It moves to Trash and can be restored there. Its memory stays in the workspace under Memory.`, async () => deleteAgent(), 'Delete Agent')}
              className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3 text-red-400 hover:text-red-300"
            >
              <Trash2Icon size={14} /> Delete
            </button>
          )}
        </div>
      </div>

      {(agent.clone_warnings?.length ?? 0) > 0 && (
        <div className="glass-panel p-5 border border-amber-500/30" role="alert">
          <h3 className="font-medium mb-1">Clone setup checklist</h3>
          <p className="text-sm text-surface-500 mb-2">This agent was cloned. Fix these before activating it:</p>
          <ul className="list-disc pl-5 text-sm space-y-1">
            {agent.clone_warnings!.map((w) => <li key={w}>{w}</li>)}
          </ul>
        </div>
      )}

      {/* ── Orchestrator membership ── */}
      {memberships.length > 0 && (
        <div className="glass-panel p-5">
          <h3 className="font-medium mb-1">Orchestrators ({memberships.length})</h3>
          <p className="text-sm text-surface-500 mb-3">This agent runs as part of these orchestrators.</p>
          <div className="space-y-2">
            {memberships.map(({ orchestrator, role }) => (
              <div key={orchestrator.id} className="flex items-center justify-between gap-3 py-2 px-3 rounded-xl bg-surface-800/50">
                <Link
                  to={paramWsId
                    ? `/workspaces/${paramWsId}/orchestrators?selected=${encodeURIComponent(orchestrator.id)}`
                    : `/orchestrators?selected=${encodeURIComponent(orchestrator.id)}`}
                  className="text-sm font-medium text-primary-400 hover:text-primary-300 truncate"
                >
                  {orchestrator.name}
                </Link>
                <span className="chip text-[11px] capitalize">{role}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Tab switcher */}
      <TabBar
        tabs={visibleTabs}
        active={agentDetailTab}
        onChange={setAgentDetailTab}
      />

      {/* ── Chat Tab ── */}
      {/* Guests chat through the capped demo endpoint, not the MCP
          gateway (which now needs a signed-in account): the demo chat
          modal below. Signed-in users get the full chat interface. */}
      {agentDetailTab === 'chat' && agent.status !== 'active' && (
        <div className="glass-panel p-4 border border-amber-500/30 flex flex-wrap items-center justify-between gap-3" role="alert">
          <p className="text-sm text-surface-300">
            This agent is {agent.status}, so it cannot run yet.
            {canWrite && !isGuest
              ? ' Activate it to chat and execute.'
              : ' A workspace member needs to activate it before it can run.'}
          </p>
          {canWrite && !isGuest && (
            <button
              type="button"
              disabled={settingStatus}
              onClick={() => setAgentStatus('active')}
              className="btn-primary flex items-center gap-2 text-sm py-1.5 px-3"
            >
              <PlayIcon size={14} className="h-3.5 w-3.5 flex-none" /><span className="whitespace-nowrap">Activate agent</span>
            </button>
          )}
        </div>
      )}
      {agentDetailTab === 'chat' && isGuest ? (
        <div className="glass-panel p-6 text-center">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-surface-800 border border-surface-700/50 flex items-center justify-center"><BotIcon size={28} className="text-surface-500" /></div>
          <p className="text-surface-400 text-sm">Guest chat runs on the demo provider key - capped, and every run is traced.</p>
          <button
            onClick={() => setChatAgent({ id: agent.id, name: agent.name, description: agent.description ?? null, model_provider: agent.model_provider ?? 'agentrouter', model_name: agent.model_name })}
            className="btn-primary mt-4"
          >
            Chat with {agent.name}
          </button>
        </div>
      ) : agentDetailTab === 'chat' ? (
        <div className="space-y-3">
          <div className="flex justify-end">
            <Link
              to={`/playground?type=agent&agentId=${encodeURIComponent(agent.id)}`}
              className="btn-secondary flex items-center gap-2 text-sm"
            >
              <PlayIcon size={14} /> Open in Playground
            </Link>
          </div>
          <ChatInterface
            systemPrompt={agent.system_prompt}
            defaultModel={agent.model_name || 'gpt-4o-mini'}
            workspaceId={wsId!}
            agentId={agent.id}
            showProviderSelector={false}
            agentStatus={agent.status}
            title={agent.name}
            height="500px"
          />
        </div>
      ) : null}
      {chatAgent && <DemoChat agent={chatAgent} onClose={() => setChatAgent(null)} />}

      {/* ── Executions Tab ── */}
      {agentDetailTab === 'executions' && (
        <div className="space-y-4">
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium">Execution History</h3>
            <div className="flex items-center gap-2">
              <button onClick={() => { qc.invalidateQueries({ queryKey: keys.agentExecutions(agentId) }); qc.invalidateQueries({ queryKey: keys.agentRuns(wsId, agentId) }) }}
                className="p-1.5 rounded-lg text-surface-500 hover:text-surface-300 hover:bg-surface-800 transition-all" title="Refresh">
                <RefreshCwIcon size={14} />
              </button>
              {isGuest ? (
                <button
                  onClick={() => setChatAgent({ id: agent.id, name: agent.name, description: agent.description ?? null, model_provider: agent.model_provider ?? 'agentrouter', model_name: agent.model_name })}
                  className="btn-primary flex items-center gap-2 text-sm py-1.5 px-3"
                >
                  <BotIcon size={14} />Chat with demo agent
                </button>
              ) : (
                <button onClick={() => execute(agent.id)} className="btn-primary flex items-center gap-2 text-sm py-1.5 px-3">
                  <PlayIcon size={14} />Execute
                </button>
              )}
            </div>
          </div>
          {executeError && (
            <div className="mb-3 p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-sm text-red-300">
              {executeError}
            </div>
          )}
          {executionsLoading || agentRunsLoading ? (
            <p className="py-8 text-center text-surface-500 text-sm">Loading executions...</p>
          ) : execList.length === 0 && agentRuns.length === 0 ? (
            <div className="py-8 text-center">
              <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-surface-800 border border-surface-700/50 flex items-center justify-center"><BotIcon size={28} className="text-surface-500" /></div>
              <p className="text-surface-500 text-sm">No executions or runs yet. Click "Execute" to start one.</p>
            </div>
          ) : (
            <div className="space-y-2">
              {execList.map((ex) => (
                <div key={ex.id} className="py-2 px-3 rounded-xl bg-surface-800/50">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-3">
                      <ActivityIcon size={14} className={cn(ex.status === 'completed' ? 'text-emerald-400' : ex.status === 'failed' ? 'text-red-400' : 'text-amber-400')} />
                      <span className="text-sm capitalize">{ex.status === 'awaiting_approval' ? 'Awaiting approval' : ex.status}</span>
                      {ex.total_tokens != null && (
                        <span className="text-xs text-surface-500">{ex.total_tokens} tokens · {formatCostUsd(Number(ex.cost_usd || 0))}</span>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-xs text-surface-500">{ex.created_at?.slice(0, 10)}</span>
                      {ex.status === 'pending' && (
                        <button onClick={() => execMutations.start.mutate(ex.id)} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Start"><PlayIcon size={12} /></button>
                      )}
                      {ex.status === 'running' && (
                        <>
                          <button onClick={() => execMutations.pause.mutate(ex.id)} className="p-1.5 rounded-lg bg-amber-500/10 text-amber-400 hover:bg-amber-500/20 transition-all" title="Pause"><PauseIcon /></button>
                          <button onClick={() => execMutations.cancel.mutate(ex.id)} className="p-1.5 rounded-lg bg-red-500/10 text-red-400 hover:bg-red-500/20 transition-all" title="Cancel"><StopIcon /></button>
                        </>
                      )}
                      {ex.status === 'paused' && (
                        <button onClick={() => execMutations.resume.mutate(ex.id)} className="p-1.5 rounded-lg bg-emerald-500/10 text-emerald-400 hover:bg-emerald-500/20 transition-all" title="Resume"><PlayIcon size={12} /></button>
                      )}
                    </div>
                  </div>
                  {(ex.status === 'completed' || ex.status === 'failed') && (
                    <div className="mt-2 pl-7">
                      <Link
                        to={`/workspaces/${wsId}/graphs?execution=${encodeURIComponent(ex.id)}`}
                        className="inline-flex items-center gap-1 text-xs text-primary-400 hover:text-primary-300 mb-1.5 transition-colors"
                      >
                        View node-level graph &rarr;
                      </Link>

                      {ex.error_message ? (
                        <p className="text-xs text-red-300/90 bg-red-500/5 border border-red-500/10 rounded-lg p-2 break-words">{ex.error_message}</p>
                      ) : ex.output_data?.response ? (
                        <p className="text-xs text-surface-300 bg-surface-900/40 border border-surface-700/20 rounded-lg p-2 break-words whitespace-pre-wrap">{String(ex.output_data.response).slice(0, 600)}</p>
                      ) : null}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="glass-panel p-5">
          <h3 className="font-medium mb-3">Runs</h3>
          <RunList
            runs={agentRuns}
            onExpand={async (runId) =>
              api
                .get(`/workspaces/${wsId}/agents/${agentId}/runs/${runId}`)
                .then((r) => r.data as PublicRun)
                .catch(() => null)
            }
            onReplay={async (runId) => {
              try {
                const r = await api.post(`/workspaces/${wsId}/agents/${agentId}/runs/${runId}/replay`, { mode: 'background' })
                toast.success('Replay started', `New run ${String(r.data.run_id || '').slice(0, 8)} is running in the background. Tool side effects run again for real.`)
              } catch (err) { toast.error('Replay failed', apiErrorDetail(err)) }
            }}
            onFork={async (runId, fromStep) => {
              try {
                const r = await api.post(`/workspaces/${wsId}/agents/${agentId}/runs/${runId}/fork`, { from_step: fromStep, mode: 'background' })
                toast.success('Fork started', `New run ${String(r.data.run_id || '').slice(0, 8)} continues from step ${fromStep}. The original run is untouched.`)
              } catch (err) { toast.error('Fork failed', apiErrorDetail(err)) }
            }}
            onOutcome={async (runId, outcome, note) => {
              try {
                const updated = await postRunOutcome(wsId, runId, outcome, note)
                toast.success(outcome ? `Run marked ${outcome}` : 'Outcome cleared')
                return updated
              } catch (err) {
                toast.error('Could not mark outcome', apiErrorDetail(err))
                throw err
              }
            }}
            onSaveSkill={async (runId) => {
              try {
                const r = await api.post(`/workspaces/${wsId}/skills/from-run`, { run_id: runId })
                toast.success('Skill saved', `${r.data.name || 'Skill'} is in the Agents page skills list. Secrets were not copied.`)
              } catch (err) { toast.error('Save skill failed', apiErrorDetail(err)) }
            }}
            onMakeTest={async (runId) => {
              try {
                const r = await api.post(`/workspaces/${wsId}/agents/${agentId}/runs/${runId}/make-test-case`, {})
                toast.success('Test case saved', `Added to ${r.data.suite_name || 'Regression from runs'} with its tool trajectory.`)
              } catch (err) { toast.error('Make test failed', apiErrorDetail(err)) }
            }}
          />
        </div>

        <div className="glass-panel p-5">
          <RunSchedules wsId={wsId} targetType="agent" targetId={agentId || ''} targetName={agent?.name} />
        </div>

        {agent && <AgentHistoryCompare agent={agent} />}

        <div className="glass-panel p-5">
          <AgentImprovements wsId={wsId} agentId={agentId || ''} />
        </div>
        </div>
      )}

      {/* ── Tools & Secrets Tab ── */}
      {agentDetailTab === 'tools' && (
        <div className="space-y-6">
          {/* ── Tool Binding ── */}
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <WrenchIcon size={16} className="text-primary-400" />
              Assigned Tools ({assignedTools.length})
            </h3>
            {assignedTools.length === 0 && unassignedTools.length === 0 && (
              <p className="text-sm text-surface-500 py-3">No tools yet. Add your first tool on the <Link to="/tools" className="text-primary-400 hover:text-primary-300">Tools page</Link>.</p>
            )}
            {assignedTools.length === 0 && unassignedTools.length > 0 && (
              <p className="text-sm text-surface-500 py-3">No tools assigned yet. Add your first tool below.</p>
            )}
            {assignedTools.length > 0 && (
              <div className="space-y-2 mb-4">
                {assignedTools.map((tool) => (
                  <div key={tool.id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-primary-500/5 border border-primary-500/10">
                    <div className="flex items-center gap-3">
                      <CheckIcon size={14} className="text-emerald-400" />
                      <span className="text-sm font-medium">{tool.name}</span>
                      <span className="chip text-[10px]">{tool.tool_type}</span>
                    </div>
                    <button
                      onClick={() => updateAgentTools({
                        agentId: agent.id,
                        removeToolId: tool.id
                      })}
                      className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                      title="Remove tool"
                    >
                      <XIcon size={12} />
                    </button>
                  </div>
                ))}
              </div>
            )}
            {unassignedTools.length > 0 && (
              <>
                <p className="text-xs text-surface-500 mb-2">Available tools | click to assign:</p>
                <div className="flex flex-wrap gap-2">
                  {unassignedTools.map((tool) => (
                    <button
                      key={tool.id}
                      onClick={() => updateAgentTools({
                        agentId: agent.id,
                        addToolId: tool.id
                      })}
                      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface-800 border border-surface-700/30 hover:bg-surface-700 hover:border-primary-500/30 transition-all text-xs"
                    >
                      <PlusIcon size={10} className="text-primary-400" />
                      {tool.name}
                      <span className="text-surface-500">({tool.tool_type})</span>
                    </button>
                  ))}
                </div>
                <p className="text-xs text-surface-500 mt-3">
                  MCP tools live on the <Link to="/tools" className="text-primary-400 hover:text-primary-300">Tools page</Link>: save one there first, then assign it here.
                </p>
              </>
            )}
          </div>

          {/* ── Secrets, by reference ── */}
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-3 flex items-center gap-2">
              <KeyIcon size={16} className="text-amber-400" />
              Secrets ({injectedSecrets.length})
            </h3>
            <p className="text-sm text-surface-500 mb-3">
              Secrets are no longer injected into agents. Use a <code className="font-mono text-surface-300">{'{{secrets.NAME}}'}</code> ref
              in a tool&apos;s auth or in the agent&apos;s instructions instead: the value is filled in on the server at run time only.
              Manage them on the <Link to="/secrets" className="text-primary-400 hover:text-primary-300">Secrets page</Link>.
            </p>
            {injectedSecrets.length === 0 ? (
              <p className="text-sm text-surface-500 py-3">No secrets attached to this agent. If an older agent still lists one below, it was stored before refs existed and is not read at run time; remove it to clean up.</p>
            ) : (
              <>
                <p className="text-xs text-surface-500 mb-2">Attached before refs existed — kept as refs, not read at run time:</p>
                <div className="space-y-2 mb-4">
                  {injectedSecrets.map((sec) => (
                    <div key={sec.id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-amber-500/5 border border-amber-500/10">
                      <div className="flex items-center gap-3">
                        <KeyIcon size={14} className="text-amber-400" />
                        <span className="text-sm font-medium">{sec.name}</span>
                        <code className="text-xs text-surface-500 font-mono">{`{{secrets.${sec.slug}}}`}</code>
                      </div>
                      <button
                        onClick={() => removeInjectedSecret({ agentId: agent.id, secret_id: sec.id })}
                        className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                        title="Remove secret"
                      >
                        <Trash2Icon size={12} />
                      </button>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* ── Publish Tab ── */}
      {agentDetailTab === 'publish' && !isGuest && (
        <GovernancePanel wsId={wsId} agentId={agent.id} />
      )}
      {agentDetailTab === 'publish' && !isGuest && (
        <DraftReview
          title="Draft and publish changes"
          draftPath={`/workspaces/${wsId}/agents/${agent.id}/draft`}
          fields={[
            { key: 'name', label: 'Name' },
            { key: 'description', label: 'Description', type: 'textarea' },
            { key: 'model_name', label: 'Model' },
            { key: 'system_prompt', label: 'System prompt', type: 'textarea' },
          ]}
          onPublished={() => qc.invalidateQueries({ queryKey: keys.agents(wsId) })}
        />
      )}
      {agentDetailTab === 'publish' && !isGuest && (
        <div className="glass-panel p-5">
          <h3 className="font-medium mb-1 flex items-center gap-2">
            <GlobeIcon size={16} className="text-primary-400" />
            Community Gallery
          </h3>
          <p className="text-sm text-surface-500 mb-4">
            {agent.published
              ? 'This agent is live in the community gallery. Anyone can inspect its system prompt and clone it into their own workspace.'
              : 'Publish this agent to share it with the community. Its name, description, system prompt and model become public; secrets and tool bindings stay in your workspace.'}
          </p>
          <div className="flex flex-wrap items-center gap-3">
            {agent.published ? (
              <>
                <span className="chip text-emerald-400 bg-emerald-500/10 border-emerald-500/20">
                  Published{agent.published_at ? ` · ${agent.published_at.slice(0, 10)}` : ''}
                </span>
                <button
                  onClick={() => togglePublish({ id: agent.id, publish: false })}
                  className="btn-secondary flex items-center gap-2 text-sm"
                >
                  Unpublish from gallery
                </button>
              </>
            ) : (
              <button
                onClick={() => togglePublish({ id: agent.id, publish: true })}
                className="btn-primary flex items-center gap-2 text-sm"
              >
                <RocketIcon size={15} />
                Publish to gallery
              </button>
            )}
            <Link to="/gallery" className="text-sm text-primary-400 hover:text-primary-300 transition-colors">
              View gallery &rarr;
            </Link>
          </div>
        </div>
      )}
      {/* ── Edit agent ── */}
      {showEdit && !isGuest && (
        <CreateModal
          title="Edit agent"
          onClose={() => setShowEdit(false)}
          footer={
            <>
              <button onClick={() => setShowEdit(false)} className="btn-secondary">Cancel</button>
              <button onClick={() => updateAgent(editForm)} disabled={!editForm.name.trim() || updating} className="btn-primary flex items-center justify-center gap-2">
                {updating ? 'Saving...' : 'Save changes'}
              </button>
            </>
          }
        >
          <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="My Agent" value={editForm.name} onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} className="input-field" /></div>
          <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label><textarea placeholder="What does this agent do?" value={editForm.description} onChange={(e) => setEditForm({ ...editForm, description: e.target.value })} className="input-field min-h-[60px] resize-none" rows={2} /></div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Model</label>
            <input type="text" value={editForm.model_name} onChange={(e) => setEditForm({ ...editForm, model_name: e.target.value })} className="input-field font-mono text-sm" />
            {agent.model_provider && <p className="text-[11px] text-surface-500 mt-1">Provider: {agent.model_provider}</p>}
          </div>
          <div><label className="block text-sm font-medium text-surface-300 mb-1.5">System Prompt</label><textarea placeholder="You are a helpful assistant..." value={editForm.system_prompt} onChange={(e) => setEditForm({ ...editForm, system_prompt: e.target.value })} className="input-field min-h-[80px] resize-none font-mono text-sm" rows={3} disabled={!!agent.prompt_id} /></div>
          {!!agent.prompt_id && <p className="text-[11px] text-surface-500 -mt-2">Bound to a prompt template - the agent runs that prompt, not this text.</p>}
          {!!agent.prompt_id && editPromptVersions.length > 0 && (
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Prompt version</label>
              <select
                value={editForm.prompt_version}
                onChange={(e) => setEditForm({ ...editForm, prompt_version: e.target.value })}
                className="select-field"
              >
                <option value="">Latest - follow new versions</option>
                {editPromptVersions.map((v) => (
                  <option key={v.version} value={String(v.version)}>v{v.version}{v.commit_message ? ` - ${v.commit_message}` : ''}</option>
                ))}
              </select>
              <p className="text-[11px] text-surface-500 mt-1">Pin a version to freeze the prompt, or follow latest. The trace shows which version ran.</p>
            </div>
          )}
          {!!agent.prompt_id && (
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Prompt label</label>
              <select
                value={editForm.prompt_label}
                onChange={(e) => setEditForm({ ...editForm, prompt_label: e.target.value })}
                className="select-field"
              >
                <option value="">No label - use the version above</option>
                <option value="staging">Staging - serve the staging version</option>
                <option value="production">Production - serve the production version</option>
              </select>
              <p className="text-[11px] text-surface-500 mt-1">A label wins over the pin: promote a version on the Prompts page and this agent serves it. The trace records the label and version.</p>
            </div>
          )}
          <div>
            <label htmlFor="edit-memory-mode" className="block text-sm font-medium text-surface-300 mb-1.5">Memory</label>
            <select
              id="edit-memory-mode"
              value={editForm.memory_mode}
              onChange={(e) => setEditForm({ ...editForm, memory_mode: e.target.value })}
              className="select-field"
            >
              {MEMORY_OPTIONS.map((m) => (
                <option key={m.value} value={m.value}>{m.label}</option>
              ))}
            </select>
            <p className="text-[11px] text-surface-500 mt-1">
              {MEMORY_OPTIONS.find((m) => m.value === editForm.memory_mode)?.desc}
            </p>
          </div>
          <label className="flex items-start gap-2 text-sm text-surface-300">
            <input
              type="checkbox"
              checked={editForm.knowledge_enabled}
              onChange={(e) => setEditForm({ ...editForm, knowledge_enabled: e.target.checked })}
              className="accent-primary-500 mt-0.5"
              data-testid="edit-knowledge-enabled"
            />
            <span>
              Use workspace knowledge
              <span className="block text-[11px] text-surface-500">
                Runs search Knowledge documents and cite sources as [1], [2].
                Add documents on the Knowledge page first.
              </span>
            </span>
          </label>
          <div className="space-y-2 rounded-xl border border-surface-700/40 p-3" data-testid="output-schema-fields">
            <label htmlFor="edit-output-schema" className="block text-sm font-medium text-surface-300">
              Output schema (JSON, optional)
            </label>
            <textarea
              id="edit-output-schema"
              data-testid="edit-output-schema"
              value={editForm.output_schema_text}
              onChange={(e) => setEditForm({ ...editForm, output_schema_text: e.target.value })}
              placeholder={'{"type":"object","required":["answer"],"properties":{"answer":{"type":"string"}}}'}
              className="input-field min-h-[96px] resize-y font-mono text-xs"
              spellCheck={false}
            />
            <p className="text-[11px] text-surface-500">
              When set, the final answer must be JSON matching this schema.
              A miss is sent back to the model with the problems listed, up
              to the retry limit, then the run fails and says why. Leave
              empty for free text answers.
            </p>
            <div>
              <label htmlFor="edit-output-retries" className="block text-xs font-medium text-surface-300 mb-1">
                Retries after a failed check (0 to 5)
              </label>
              <input
                id="edit-output-retries"
                data-testid="edit-output-retries"
                type="number"
                min={0}
                max={5}
                value={editForm.output_max_retries}
                onChange={(e) => setEditForm({ ...editForm, output_max_retries: e.target.value })}
                className="input-field text-sm w-28"
              />
            </div>
          </div>
          <div className="space-y-3 rounded-xl border border-surface-700/40 p-3" data-testid="budget-envelope-fields">
            <label className="flex items-start gap-2 text-sm text-surface-300">
              <input
                type="checkbox"
                checked={editForm.envelope_enabled}
                onChange={(e) => setEditForm({ ...editForm, envelope_enabled: e.target.checked })}
                className="accent-primary-500 mt-0.5"
                data-testid="edit-envelope-enabled"
              />
              <span>
                Budget envelope
                <span className="block text-[11px] text-surface-500">
                  As this agent nears its budget cap, switch to a cheaper fallback model instead of failing mid-run.
                </span>
              </span>
            </label>
            {editForm.envelope_enabled && (
              <>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div>
                    <label htmlFor="edit-envelope-downgrade" className="block text-xs font-medium text-surface-300 mb-1">Downgrade at (% of cap)</label>
                    <input
                      id="edit-envelope-downgrade"
                      type="number"
                      min={1}
                      max={100}
                      value={editForm.envelope_downgrade_at_pct}
                      onChange={(e) => setEditForm({ ...editForm, envelope_downgrade_at_pct: e.target.value })}
                      placeholder="80"
                      className="input-field text-sm"
                    />
                  </div>
                  <div>
                    <label htmlFor="edit-envelope-fallback-provider" className="block text-xs font-medium text-surface-300 mb-1">Fallback provider</label>
                    <input
                      id="edit-envelope-fallback-provider"
                      type="text"
                      value={editForm.envelope_fallback_provider}
                      onChange={(e) => setEditForm({ ...editForm, envelope_fallback_provider: e.target.value })}
                      placeholder="e.g. mistral"
                      className="input-field text-sm"
                    />
                  </div>
                </div>
                <div>
                  <label htmlFor="edit-envelope-fallback-model" className="block text-xs font-medium text-surface-300 mb-1">Fallback model</label>
                  <input
                    id="edit-envelope-fallback-model"
                    type="text"
                    value={editForm.envelope_fallback_model}
                    onChange={(e) => setEditForm({ ...editForm, envelope_fallback_model: e.target.value })}
                    placeholder="Cheaper model to finish the run on"
                    className="input-field font-mono text-sm"
                  />
                </div>
                <label className="flex items-start gap-2 text-sm text-surface-300">
                  <input
                    type="checkbox"
                    checked={editForm.envelope_partial_at_cap}
                    onChange={(e) => setEditForm({ ...editForm, envelope_partial_at_cap: e.target.checked })}
                    className="accent-primary-500 mt-0.5"
                    data-testid="edit-envelope-partial"
                  />
                  <span>
                    Return a partial result at the cap
                    <span className="block text-[11px] text-surface-500">
                      Land with what is done so far, marked partial, instead of failing the run.
                    </span>
                  </span>
                </label>
              </>
            )}
          </div>
        </CreateModal>
      )}
    </div>
  )
}

