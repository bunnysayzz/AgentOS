import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  BotIcon, CopyIcon, GlobeIcon, PlusIcon, Trash2Icon,
} from '@/components/Icons'
import { useIsGuest } from '@/utils/guest'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { fetchSetupStatus } from '@/services/demo'
import api from '@/services/api'
import { fetchAgents } from '@/services/graphql'
import { apiErrorMessage, AgentConfig, ModelListResponse } from '@/types/api'
import PageHeader from '@/components/PageHeader'
import ItemIcon from '@/components/ItemIcon'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import AgentSkills, { AgentCompare } from '@/components/AgentSkills'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { deletedWithUndo } from '@/utils/trash'

interface Agent {
  id: string; name: string; description?: string; system_prompt?: string;
  prompt_id?: string | null; prompt_version?: number | null;
  status: string; model_name: string; model_provider?: string;
  tool_ids?: string[]; config?: AgentConfig; created_at: string;
  published?: boolean
}

type AgentCreateResult = Agent & { agent?: Agent }

interface ProviderConfig {
  provider: string
  default_model: string | null
  is_configured: boolean
  base_url: string | null
}

// Provider list for the inline connect step (same defaults as the
// backend metadata). No longer a fallback for the dropdowns: with no
// key configured the form shows the connect step instead.
const KNOWN_PROVIDERS: { provider: string; label: string; default_model: string }[] = [
  { provider: 'openai', label: 'OpenAI', default_model: 'gpt-4o' },
  { provider: 'anthropic', label: 'Anthropic', default_model: 'claude-3-5-sonnet-20241022' },
  { provider: 'google', label: 'Google Gemini', default_model: 'gemini-2.0-flash' },
  { provider: 'groq', label: 'Groq', default_model: 'openai/gpt-oss-120b' },
  { provider: 'deepseek', label: 'DeepSeek', default_model: 'deepseek-chat' },
  { provider: 'openrouter', label: 'OpenRouter', default_model: 'meta-llama/llama-3.3-70b-instruct:free' },
  { provider: 'mistral', label: 'Mistral AI', default_model: 'mistral-large-latest' },
  { provider: 'cerebras', label: 'Cerebras', default_model: 'gpt-oss-120b' },
]

const DEFAULT_MODELS: Record<string, string> = Object.fromEntries(
  KNOWN_PROVIDERS.map((p) => [p.provider, p.default_model]),
)

function providerLabel(provider: string): string {
  return KNOWN_PROVIDERS.find((p) => p.provider === provider)?.label
    || provider.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase())
}

const DEFAULT_FORM = {
  name: '', description: '', system_prompt: '',
  model_provider: 'openai', model_name: 'gpt-4o', memory_mode: 'workspace',
}

export default function Agents() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Agents" description="Select a workspace to view agents" wsId={wsId}>
      {(wsId) => <AgentsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function AgentsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const isGuest = useIsGuest()
  const { canAdmin } = useWorkspaceRole(wsId)
  const navigate = useNavigate()

  // The detail page reads the same agents cache: put the created row
  // in now, so the navigate below lands on a real agent instead of
  // the "not found" the refetch used to race. Same #218 pattern as
  // the workspaces list; the invalidate still refetches, the server
  // stays the source of truth.
  const cacheCreatedAgent = (data: AgentCreateResult | undefined, fallback: { name: string; description: string; system_prompt: string; model_name: string; model_provider: string }) => {
    const raw = data?.agent ?? data
    if (!raw?.id) return
    const created: Agent = {
      id: raw.id,
      name: raw.name || fallback.name,
      description: raw.description ?? fallback.description,
      system_prompt: raw.system_prompt ?? fallback.system_prompt,
      prompt_id: raw.prompt_id ?? null,
      prompt_version: raw.prompt_version ?? null,
      status: raw.status || 'active',
      model_name: raw.model_name || fallback.model_name,
      model_provider: raw.model_provider ?? fallback.model_provider,
      tool_ids: raw.tool_ids ?? [],
      config: raw.config,
      created_at: raw.created_at || new Date().toISOString(),
      published: raw.published ?? false,
    }
    qc.setQueryData<Agent[]>(keys.agents(wsId), (old) => {
      const list = Array.isArray(old) ? old : []
      return list.some((a) => a.id === created.id) ? list : [...list, created]
    })
  }
  const [showCreate, setShowCreate] = useState(false)
  const [form, setForm] = useState(DEFAULT_FORM)
  const [promptId, setPromptId] = useState('')
  // Inline provider connect (shown when nothing is configured yet):
  // provider + key for the first connection, from the same known list.
  const [connectProvider, setConnectProvider] = useState('openai')
  const [connectKey, setConnectKey] = useState('')
  const [connectError, setConnectError] = useState('')
  const [searchParams, setSearchParams] = useSearchParams()
  const [search, setSearch] = useState('')

  // Deep links: /agents?open=<id> (old Gallery clone link) now routes to
  // the real detail route; /agents?new=1 opens the create form (dashboard CTA).

  // Operator-configured default model (setup / Admin UI) seeds the New
  // Agent form instead of the hardcoded gpt-4o.
  const { data: setupStatus } = useQuery({
    queryKey: keys.setupStatus,
    queryFn: fetchSetupStatus,
    staleTime: 10 * 60_000,
    retry: false,
  })
  const openCreate = () => {
    if (setupStatus?.default_model) {
      setForm((f) => ({ ...f, model_name: setupStatus.default_model! }))
    }
    if (setupStatus?.default_provider) {
      setForm((f) => ({ ...f, model_provider: setupStatus.default_provider! }))
    }
    setShowCreate(true)
  }

  useEffect(() => {
    const openId = searchParams.get('open')
    if (openId) {
      navigate(`/agents/${encodeURIComponent(openId)}`, { replace: true })
      return
    }
    if (searchParams.get('new') === '1') {
      setShowCreate(true)
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Run once on mount - the params are entry points, not live state.
  }, [])

  const { data: agents, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => fetchAgents({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  // ── Provider picker: configured providers first ──
  const { data: providerConfigs, isLoading: providersLoading, isError: providersError } = useQuery({
    queryKey: keys.providerConfigs,
    queryFn: () => api.get('/mcp/providers').then((r) => r.data),
    enabled: showCreate,
    staleTime: 5 * 60_000,
  })
  const configList: ProviderConfig[] = Array.isArray(providerConfigs) ? providerConfigs : []
  const configured = configList.filter((c) => c.is_configured)
  // No fallback list: offering all 8 known providers when none has a
  // key lets you build an agent that cannot run. With nothing
  // configured the form shows the connect step instead (below).
  const providerOptions = configured.map((c) => ({
    provider: c.provider,
    label: providerLabel(c.provider),
    default_model: c.default_model || DEFAULT_MODELS[c.provider] || 'gpt-4o',
  }))
  const noProvider = configured.length === 0 && !providersLoading && !providersError
  const providersPending = providersLoading || (showCreate && providerConfigs === undefined && !providersError)
  const providerSettled = !providersPending && !providersError
    && configured.some((c) => c.provider === form.model_provider)

  // First configured provider wins as the form default when the
  // current pick is not configured at all (the old hardcoded openai
  // default may not be in the list). The guard stops it looping: once
  // the pick is in the list, this does nothing.
  useEffect(() => {
    if (providersLoading) return
    const list: ProviderConfig[] = Array.isArray(providerConfigs) ? providerConfigs : []
    const cfg = list.filter((c) => c.is_configured)
    if (cfg.length === 0) return
    if (cfg.some((c) => c.provider === form.model_provider)) return
    const first = cfg[0]
    setForm((f) => ({ ...f, model_provider: first.provider, model_name: first.default_model || DEFAULT_MODELS[first.provider] || 'gpt-4o' }))
  }, [providerConfigs, providersLoading, form.model_provider])

  // ── Model picker: live models for the selected provider ──
  const { data: modelList } = useQuery({
    queryKey: keys.mcpModels(form.model_provider),
    queryFn: () => api.get<ModelListResponse>('/mcp/models', { params: { provider: form.model_provider } }).then((r) => r.data),
    enabled: showCreate && !!form.model_provider,
    staleTime: 5 * 60_000,
  })
  const apiModels: string[] = Array.isArray(modelList?.models)
    ? modelList.models.map((m) => m.model_name).filter(Boolean)
    : []
  const providerDefault = providerOptions.find((p) => p.provider === form.model_provider)?.default_model
    || DEFAULT_MODELS[form.model_provider]
    || 'gpt-4o'
  const modelOptions = Array.from(new Set(
    [...apiModels, providerDefault, form.model_name].filter(Boolean),
  ))

  // ── Prompt picker: workspace prompt templates ──
  const { data: prompts } = useQuery({
    queryKey: keys.prompts(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: showCreate && !!wsId,
    staleTime: 5 * 60_000,
  })
  const promptList: { id: string; name: string; description?: string }[] =
    Array.isArray(prompts) ? prompts : []

  const handleProviderChange = (provider: string) => {
    const def = providerOptions.find((p) => p.provider === provider)?.default_model
      || DEFAULT_MODELS[provider]
      || 'gpt-4o'
    setForm((f) => ({ ...f, model_provider: provider, model_name: def }))
  }

  // Picking a prompt binds the agent to it: the agent always follows
  // the prompt's latest version (pinning lives on the detail page).
  // Nothing is copied into the system prompt box.
  const handlePromptChange = (id: string) => {
    setPromptId(id)
  }

  // ── Gallery publish / unpublish ──
  const { mutate: togglePublish } = useMutation({
    mutationFn: ({ id, publish }: { id: string; publish: boolean }) =>
      (publish ? api.post : api.delete)(`/workspaces/${wsId}/agents/${id}/publish`).then((r) => r.data),
    onSuccess: (_data, { publish }) => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      toast.success('Gallery updated', publish
        ? 'The agent was published to the community gallery.'
        : 'The agent was removed from the community gallery.')
    },
    onError: (err: unknown) =>
      toast.error('Could not update gallery', apiErrorMessage(err, 'Failed to update the gallery.')),
  })

  // ── Duplicate an agent (#472): copy lands draft and unpublished ──
  const { mutate: duplicateAgent } = useMutation({
    mutationFn: (agentId: string) =>
      api.post(`/workspaces/${wsId}/agents/${agentId}/duplicate`).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      toast.success('Agent duplicated', `"${data?.name ?? 'Copy'}" is a draft. Review it, then set it active.`)
      if (data?.id) navigate(`/agents/${data.id}`)
    },
    onError: (err: unknown) => toast.error('Could not duplicate agent', apiErrorMessage(err)),
  })

  // ── Delete an agent ──
  // Same confirm-then-delete as the Tools page, Admin only. The list
  // had no delete control at all, same as the detail page. The delete
  // answers which workflows are left with nodes bound to this agent:
  // those nodes are flagged orphaned on the canvas, and the toast
  // names the workflows instead of the delete looking clean while a
  // workflow quietly breaks.
  const { mutate: deleteAgent } = useMutation({
    mutationFn: (agentId: string) =>
      api.delete(`/workspaces/${wsId}/agents/${agentId}`).then((r) => r.data),
    // Drop the row from the list at once (same optimistic pattern as
    // PR #218 for workspaces and PR #243 elsewhere): invalidate-only
    // left the deleted agent in the list and the count until the
    // refetch came back, and a slow or failed refetch left it there
    // until a reload. The refetch below still runs, the server stays
    // the source of truth.
    onMutate: async (agentId) => {
      await qc.cancelQueries({ queryKey: keys.agents(wsId) })
      const previous = qc.getQueryData<Agent[]>(keys.agents(wsId))
      qc.setQueryData<Agent[]>(keys.agents(wsId), (old) =>
        (old ?? []).filter((a) => a.id !== agentId),
      )
      return { previous }
    },
    onError: (err, _agentId, ctx) => {
      if (ctx?.previous) qc.setQueryData(keys.agents(wsId), ctx.previous)
      toast.error('Could not delete agent', apiErrorMessage(err))
    },
    onSuccess: (data, agentId) => {
      const affected = (data?.affected_workflows ?? []) as { name: string }[]
      deletedWithUndo({
        workspaceId: wsId, type: 'agent', id: agentId,
        title: 'Agent moved to trash',
        message: affected.length > 0
          ? `Its nodes in ${affected.map((w) => `"${w.name}"`).join(', ')} are now orphaned - rebind or delete them on the canvas. Restore it from Trash any time.`
          : 'Restore it from Trash any time.',
        onRestored: () => {
          qc.invalidateQueries({ queryKey: keys.agents(wsId) })
          qc.invalidateQueries({ queryKey: keys.trash(wsId) })
        },
      })
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      qc.invalidateQueries({ queryKey: keys.teams(wsId) })
      qc.invalidateQueries({ queryKey: keys.orchestrators(wsId) })
      qc.invalidateQueries({ queryKey: keys.gallery })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
    },
  })

  // ── Connect the first provider, inline in this form ──
  // Same PUT the Providers page uses; no key detection here, the
  // provider is picked explicitly above.
  const { mutate: connectProviderKey, isPending: connecting } = useMutation({
    mutationFn: () =>
      api.put(`/mcp/providers/${connectProvider}`, {
        provider: connectProvider,
        api_key: connectKey.trim(),
        base_url: null,
        default_model: null,
      }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.providerConfigs })
      const def = DEFAULT_MODELS[connectProvider] || 'gpt-4o'
      setForm((f) => ({ ...f, model_provider: connectProvider, model_name: def }))
      setConnectKey('')
      setConnectError('')
      toast.success('Provider connected', `${providerLabel(connectProvider)} is ready - pick a model and create the agent.`)
    },
    onError: (err: unknown) => setConnectError(apiErrorMessage(err, 'Could not save that key.')),
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post<AgentCreateResult>(`/workspaces/${wsId}/agents/`, {
      name: d.name,
      description: d.description,
      system_prompt: d.system_prompt,
      prompt_id: promptId || null,
      // Always follow the prompt's latest version; pinning is offered
      // on the agent detail page, not here.
      prompt_version: null,
      model_provider: d.model_provider,
      model_name: d.model_name,
      // Workspace memory is on for every new agent; the select is gone
      // from this form, the detail page is where it changes.
      config: { memory_mode: 'workspace', memory_enabled: true },
    }).then((r) => r.data),
    onSuccess: (data) => {
      cacheCreatedAgent(data, form)
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setShowCreate(false)
      setForm(DEFAULT_FORM)
      setPromptId('')
      // Land on the Tools tab so the first thing you see is adding a
      // tool, not an empty chat.
      const newId = data?.id || data?.agent?.id
      if (newId) navigate(`/agents/${newId}?tab=tools`)
      toast.success('Agent created', `"${data?.name || form.name}" is ready. Add its first tool.`)
    },
  })

  // ── Curated templates: one-click creation ──
  const { data: templates } = useQuery({
    queryKey: keys.agentTemplates,
    queryFn: () => api.get('/templates').then((r) => r.data),
    staleTime: 5 * 60_000,
  })
  const templateList: { id: string; name: string; description?: string; tool_slugs?: string[]; knowledge_enabled?: boolean }[] = Array.isArray(templates) ? templates : []

  const { mutate: createFromTemplate, isPending: creatingFromTemplate } = useMutation({
    mutationFn: (templateId: string) =>
      api.post<AgentCreateResult>(`/workspaces/${wsId}/agents/from-template`, { template_id: templateId }).then((r) => r.data),
    onSuccess: (data) => {
      cacheCreatedAgent(data, { ...DEFAULT_FORM, name: data?.name || data?.agent?.name || 'Template agent' })
      qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setShowCreate(false)
      const newId = data?.id || data?.agent?.id
      if (newId) navigate(`/agents/${newId}?tab=tools`)
      toast.success('Agent created', 'Template agent added with its tools bound, ready to run.')
    },
    onError: (err: unknown) =>
      toast.error('Could not create agent', apiErrorMessage(err, 'Failed to create from template.')),
  })

  const list: Agent[] = Array.isArray(agents) ? agents : []
  const visible = search.trim()
    ? list.filter((a) => `${a.name} ${a.description ?? ''} ${a.model_name}`.toLowerCase().includes(search.trim().toLowerCase()))
    : list


  // ── Agent List View ──
  // While the query is still running there is no count to show: the
  // subtitle used to read "0 agents" over the loading skeletons, and a
  // failed query rendered the "No agents yet" empty state, which reads
  // as deleted data. Loading shows a loading line, failure shows the
  // error card with Retry, and only a loaded empty list is an empty
  // state.
  return (
    <div className="space-y-6">
      <PageHeader
        title="Agents"
        subtitle={isError ? undefined : isLoading ? 'Loading agents…' : `${list.length} agent${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={isGuest ? (<Link to="/login?next=/agents&reason=Creating+agents+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating agents needs an account"><PlusIcon size={16} />Sign in to create</Link>) : (<button onClick={openCreate} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Agent</button>)}
      />
      {isError && list.length > 0 && <StaleBadge onRetry={refetch} />}
      {list.length > 3 && (
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search agents by name, description or model"
          aria-label="Search agents"
          className="input w-full max-w-md"
        />
      )}
      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : isError && list.length === 0 ? (
        <ListErrorCard title="Could not load agents" error={error} onRetry={refetch} />
      ) : list.length === 0 ? (
        <EmptyState
          icon={<BotIcon size={24} />}
          title="No agents yet"
          description="Create your first AI agent"
          action={isGuest ? (<Link to="/login?next=/agents&reason=Creating+agents+needs+an+account" className="btn-primary">Sign in to create</Link>) : (<button onClick={openCreate} className="btn-primary">Create Agent</button>)}
        />
      ) : (
        visible.length === 0 ? (
        <p className="text-sm text-surface-500">No agents match "{search}".</p>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {visible.map((agent) => (
            <div
              key={agent.id}
              onClick={() => navigate(`/agents/${agent.id}`)}
              className="card group cursor-pointer flex flex-col"
            >
              {/* Top row: icon tile + publish toggle */}
              <div className="flex items-start justify-between mb-4">
                <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/25 to-primary-700/25 border border-primary-500/15 flex items-center justify-center shadow-lg shadow-primary-500/10">
                  <ItemIcon kind="agent" name={agent.name} description={agent.description} size={20} className="text-primary-400" />
                </div>
                {/* Publish toggle + delete - signed-in owners only; guests never
                    publish to the gallery (login-required, with reason), and
                    delete needs Admin (the API enforces it). */}
                {!isGuest && (
                  <div className="flex items-center gap-1">
                    {canAdmin && (
                      <button
                        onClick={(e) => { e.stopPropagation(); confirm.danger('Delete agent?', `Delete "${agent.name}"? It moves to Trash and can be restored there. Its memory stays in the workspace under Memory.`, async () => deleteAgent(agent.id), 'Delete Agent') }}
                        className="p-2 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                        title="Delete agent"
                      >
                        <Trash2Icon size={15} />
                      </button>
                    )}
                    <button
                      onClick={(e) => { e.stopPropagation(); duplicateAgent(agent.id) }}
                      className="p-2 rounded-lg text-surface-500 hover:text-primary-400 hover:bg-surface-800 border border-transparent transition-all"
                      title="Duplicate agent (draft copy)"
                      aria-label={`Duplicate ${agent.name}`}
                    >
                      <CopyIcon size={15} />
                    </button>
                    <button
                      onClick={(e) => { e.stopPropagation(); togglePublish({ id: agent.id, publish: !agent.published }) }}
                      className={cn(
                        'p-2 rounded-lg transition-all',
                        agent.published
                          ? 'text-primary-300 bg-primary-500/10 border border-primary-500/25'
                          : 'text-surface-500 hover:text-primary-400 hover:bg-surface-800 border border-transparent',
                      )}
                      title={agent.published ? 'Unpublish from gallery' : 'Publish to community gallery'}
                    >
                      <GlobeIcon size={15} />
                    </button>
                  </div>
                )}
              </div>

              <h3 className="font-medium text-surface-100 group-hover:text-primary-300 transition-colors">
                {agent.name}
              </h3>
              <p className="text-sm text-surface-500 mt-1 mb-4 line-clamp-2 flex-1">
                {agent.description || 'No description'}
              </p>

              {/* Footer: status + model + tools */}
              <div className="flex items-center gap-2 flex-wrap">
                <span
                  className={cn(
                    'inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-medium border',
                    agent.status === 'active'
                      ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
                      : 'text-amber-400 bg-amber-500/10 border-amber-500/20',
                  )}
                >
                  <span className={cn('w-1.5 h-1.5 rounded-full', agent.status === 'active' ? 'bg-emerald-400 pulse-dot' : 'bg-amber-400')} />
                  {agent.status}
                </span>
                <span className="chip text-[11px] font-mono">{agent.model_name}</span>
                {agent.tool_ids?.length ? <span className="chip text-[11px]">{agent.tool_ids.length} {agent.tool_ids.length === 1 ? 'tool' : 'tools'}</span> : null}
                {agent.prompt_id ? <span className="chip text-[11px]">{promptList.find((p) => p.id === agent.prompt_id)?.name ?? 'Prompt'} · {agent.prompt_version != null ? `v${agent.prompt_version}` : 'latest'}</span> : null}
                {agent.published ? <span className="chip text-[11px] text-primary-300 bg-primary-500/10 border-primary-500/20">published</span> : null}
              </div>
            </div>
          ))}
        </div>
      ))}
      <AgentSkills wsId={wsId} isGuest={isGuest} />
      <AgentCompare agents={list} />
      {showCreate && !isGuest && (
        <CreateModal
          title="Create Agent"
          wide
          onClose={() => { setShowCreate(false); setForm(DEFAULT_FORM); setPromptId(''); setConnectKey(''); setConnectError('') }}
          footer={
            <>
              <button onClick={() => { setShowCreate(false); setForm(DEFAULT_FORM); setPromptId(''); setConnectKey(''); setConnectError('') }} className="btn-secondary">Cancel</button>
              <button onClick={() => { if (providerSettled) create(form) }} disabled={!form.name.trim() || creating || noProvider || !providerSettled} title={noProvider ? 'Connect a provider first' : providersPending ? 'Loading providers…' : providersError ? 'Providers failed to load - reopen the form to retry' : !providerSettled ? 'Loading providers…' : undefined} className="btn-primary flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Create</>}
              </button>
            </>
          }
        >

            {/* One-click templates */}
            {templateList.length > 0 && (
              <div className="mb-4">
                <p className="microlabel mb-2">Start from a template</p>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-44 overflow-y-auto pr-1">
                  {templateList.map((t) => (
                    <button
                      key={t.id}
                      onClick={() => createFromTemplate(t.id)}
                      disabled={creatingFromTemplate}
                      className="flex items-start gap-2.5 px-3 py-2.5 rounded-xl bg-surface-800/50 border border-surface-700/30 hover:border-primary-500/40 hover:bg-surface-800 text-left transition-all group disabled:opacity-50"
                    >
                      <ItemIcon kind="agent" name={t.name} description={t.description} size={15} className="text-primary-400 mt-0.5 flex-shrink-0" />
                      <span className="min-w-0">
                        <span className="block text-sm font-medium text-surface-200 group-hover:text-primary-300 transition-colors">
                          {t.name}
                        </span>
                        <span className="block text-[11px] text-surface-500 leading-snug line-clamp-2 mt-0.5">
                          {t.description || 'Ready-to-use agent template'}
                        </span>
                        {((t.tool_slugs || []).length > 0 || t.knowledge_enabled) && (
                          <span className="block text-[11px] text-surface-400 leading-snug mt-1">
                            Includes: {[...(t.tool_slugs || []), ...(t.knowledge_enabled ? ['knowledge citations'] : [])].join(' · ')}
                          </span>
                        )}
                      </span>
                    </button>
                  ))}
                </div>
                <div className="flex items-center gap-3 my-3">
                  <span className="h-px flex-1 bg-white/[0.06]" />
                  <span className="text-[10px] text-surface-500 uppercase tracking-widest">or build from scratch</span>
                  <span className="h-px flex-1 bg-white/[0.06]" />
                </div>
              </div>
            )}

              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="My Agent" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label><textarea placeholder="What does this agent do?" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className="input-field min-h-[60px] resize-none" rows={2} /></div>
              {/* No provider configured yet: one step, connect a provider
                  first, right here. The Provider/Model dropdowns stay
                  hidden until there is a key to run on, so the form can
                  never build an agent that cannot run. While the fetch
                  loads or fails, the dropdowns show as before instead
                  of blaming the user's setup for a network blip. */}
              {noProvider ? (
                <div className="rounded-xl border border-primary-500/25 bg-primary-500/5 p-4 space-y-3">
                  <p className="text-sm font-medium text-surface-200">Connect a provider first</p>
                  <p className="text-xs text-surface-500">An agent needs a provider key to run. Paste one and this form carries on.</p>
                  <div>
                    <label className="block text-sm font-medium text-surface-300 mb-1.5">Provider</label>
                    <select
                      value={connectProvider}
                      onChange={(e) => setConnectProvider(e.target.value)}
                      className="select-field"
                    >
                      {KNOWN_PROVIDERS.map((p) => (
                        <option key={p.provider} value={p.provider}>{p.label}</option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-sm font-medium text-surface-300 mb-1.5">API key</label>
                    <input
                      type="password"
                      placeholder="Paste your API key"
                      value={connectKey}
                      onChange={(e) => setConnectKey(e.target.value)}
                      className="input-field"
                    />
                  </div>
                  {connectError && <p className="text-xs text-red-400">{connectError}</p>}
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => connectProviderKey()}
                      disabled={connectKey.trim().length < 3 || connecting}
                      className="btn-primary text-sm disabled:opacity-40"
                    >
                      {connecting ? 'Connecting…' : 'Connect provider'}
                    </button>
                    <Link to="/providers" className="text-xs text-primary-400 hover:text-primary-300">All providers &rarr;</Link>
                  </div>
                </div>
              ) : (
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
                <div>
                  <label className="block text-sm font-medium text-surface-300 mb-1.5">Provider</label>
                  <select
                    value={form.model_provider}
                    onChange={(e) => handleProviderChange(e.target.value)}
                    className="select-field"
                    aria-label="Provider"
                    aria-busy={providersPending}
                    disabled={providersPending}
                  >
                    {providersPending ? (
                      <option value={form.model_provider}>Loading providers…</option>
                    ) : providerOptions.map((p) => (
                      <option key={p.provider} value={p.provider}>{p.label}</option>
                    ))}
                  </select>
                  {providersError && (
                    <p className="text-[11px] text-surface-500 mt-1">Could not load providers - reopen the form to retry.</p>
                  )}
                </div>
                <div>
                  <label className="block text-sm font-medium text-surface-300 mb-1.5">Model</label>
                  <select
                    value={form.model_name}
                    onChange={(e) => setForm({ ...form, model_name: e.target.value })}
                    className="select-field"
                    title={providersPending ? 'Loading models…' : form.model_name}
                    aria-label="Model"
                    aria-busy={providersPending}
                    disabled={providersPending}
                  >
                    {providersPending ? (
                      <option value={form.model_name}>Loading models…</option>
                    ) : modelOptions.map((m) => (
                      <option key={m} value={m}>{m}</option>
                    ))}
                  </select>
                </div>
              </div>
              )}
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Prompt template{' '}<span className="text-surface-500 font-normal">(optional)</span></label>
                <select
                  value={promptId}
                  onChange={(e) => handlePromptChange(e.target.value)}
                  className="select-field"
                >
                  <option value="">No template - write your own prompt</option>
                  {promptList.map((p) => (
                    <option key={p.id} value={p.id}>{p.name}</option>
                  ))}
                </select>
                {promptId && <p className="text-[11px] text-surface-500 mt-1">Bound to a prompt template - the agent follows its latest version.</p>}
              </div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">System Prompt</label><textarea placeholder="You are a helpful assistant..." value={form.system_prompt} onChange={(e) => setForm({ ...form, system_prompt: e.target.value })} className="input-field min-h-[80px] resize-none font-mono text-sm" rows={3} disabled={!!promptId} /></div>
              {!!promptId && <p className="text-[11px] text-surface-500 -mt-2">Bound to a prompt template - the agent runs that prompt, not this text.</p>}
        </CreateModal>
      )}
    </div>
  )
}


