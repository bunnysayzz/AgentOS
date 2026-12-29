import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  BotIcon, EyeIcon, GlobeIcon, LogInIcon,
  RocketIcon, SearchIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { fetchGalleryAgents } from '@/services/graphql'
import { apiErrorMessage } from '@/types/api'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import { useAuthStore } from '@/stores/authStore'
import { isLocalMode } from '@/utils/localMode'
import { toast } from '@/stores/toastStore'
import DemoChat from '@/components/DemoChat'
import { type DemoAgent } from '@/services/demo'
import { keys } from '@/api/keys'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceStore } from '@/stores/workspaceStore'

interface GalleryAgent {
  id: string
  name: string
  description?: string | null
  system_prompt?: string | null
  model_provider: string
  model_name: string
  temperature?: number
  max_tokens?: number
  status: string
  author_username: string
  workspace_name: string
  tool_count?: number
  clone_count?: number
  tags?: string[]
  clone_warnings?: string[]
  featured?: boolean
  published_at?: string | null
  created_at?: string
}

export default function Gallery() {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const selectedWsId = useWorkspaceId()
  const [detail, setDetail] = useState<GalleryAgent | null>(null)
  const [cloneError, setCloneError] = useState('')
  const [chatAgent, setChatAgent] = useState<DemoAgent | null>(null)
  const [search, setSearch] = useState('')
  const [selectedTag, setSelectedTag] = useState<string | null>(null)

  const { data: agents, isLoading, isError, refetch } = useQuery({
    queryKey: keys.gallery,
    queryFn: () => fetchGalleryAgents(),
  })

  const { mutate: clone, isPending: cloning } = useMutation({
    mutationFn: (id: string) =>
      api
        .post<GalleryAgent>(
          `/gallery/${id}/clone`,
          selectedWsId ? { workspace_id: selectedWsId } : undefined,
        )
        .then((r) => r.data),
    onSuccess: (agent) => {
      qc.invalidateQueries({ queryKey: keys.agents() })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      qc.invalidateQueries({ queryKey: keys.gallery })
      const warnings = agent.clone_warnings ?? []
      toast.success(
        'Agent cloned',
        warnings.length > 0
          ? `"${agent.name}" was added as a draft. Heads up: ${warnings.join(' ')}`
          : `"${agent.name}" was added to your workspace as a draft.`,
      )
      // Land inside the freshly cloned agent, ready to run or edit.
      navigate(`/agents/${agent.id}`)
    },
    onError: (err: unknown) => {
      setCloneError(apiErrorMessage(err, 'Failed to clone this agent.'))
    },
  })

  // Signed-in users never see the guest demo in the gallery, so an
  // empty gallery used to hide the usecase entirely. One click loads
  // their own copy: agents with real tools, the ticket workflow,
  // eval, A/B and budget, in a workspace they own.
  const setSelectedWorkspace = useWorkspaceStore((s) => s.setSelectedWorkspace)
  const { mutate: seedUsecase, isPending: seedingUsecase } = useMutation({
    mutationFn: () => api.post('/demo/seed').then((r) => r.data),
    onSuccess: (data: { id: string }) => {
      qc.invalidateQueries({ queryKey: keys.workspaces })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setSelectedWorkspace(data.id)
      toast.success('Usecase demo loaded', 'Your own copy is ready: agents, ticket workflow, eval and budget.')
      navigate(`/workspaces/${data.id}`)
    },
    onError: (err: unknown) =>
      toast.error('Could not load the use case demo', apiErrorMessage(err)),
  })

  const list: GalleryAgent[] = Array.isArray(agents) ? agents : []
  const allTags = Array.from(new Set(list.flatMap((a) => a.tags || [])))
  const filteredList = list.filter((a) => {
    const matchesSearch = !search ||
      a.name.toLowerCase().includes(search.toLowerCase()) ||
      (a.description || '').toLowerCase().includes(search.toLowerCase())
    const matchesTag = !selectedTag || (a.tags || []).includes(selectedTag)
    return matchesSearch && matchesTag
  })
  const featured = filteredList.filter((a) => a.featured)
  const regular = filteredList.filter((a) => !a.featured)

  const handleUse = (agent: GalleryAgent) => {
    setCloneError('')
    // Local mode: the local user is always signed in - clone straight away
    // instead of redirecting guests to /login.
    if (!isAuthenticated && !isLocalMode()) {
      navigate('/login?redirect=/gallery')
      return
    }
    clone(agent.id)
  }

  return (
    <div className="space-y-6">
      {/* Page header */}
      <div>
        <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-primary-500/10 border border-primary-500/25 text-primary-300 text-xs font-medium mb-3">
          <GlobeIcon size={13} />
          Community agent gallery
        </div>
        <h1 className="text-[32px] font-extrabold">Gallery</h1>
        <p className="text-surface-400 text-sm mt-1">
          Browse agents built by the community, inspect their system prompts, and clone
          any of them into your workspace with one click.
        </p>
      </div>

      {/* Starter pack (#462): findable from Gallery too, including
          while searching agents for "starter". Install happens on
          the Dashboard, in the user's own workspace. */}
      <section className="glass-panel p-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h2 className="font-medium text-sm">Starter pack</h2>
          <p className="text-sm text-surface-400 mt-1">
            Weather, currency and QR tools, three agents bound to real tools,
            prompt templates and a Morning Brief workflow, installed into
            your own workspace in one click.
          </p>
        </div>
        <Link
          to={isAuthenticated ? '/dashboard' : '/login?next=/dashboard&reason=Installing+the+starter+pack+needs+an+account'}
          className="btn-primary flex-shrink-0 text-center"
        >
          {isAuthenticated ? 'Open starter pack' : 'Sign in for starter pack'}
        </Link>
      </section>

      {/* Search & Filters */}
      <div className="flex flex-col sm:flex-row gap-4">
        <div className="flex-1 relative">
          <input
            type="text"
            placeholder="Search agents..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input-field pl-10"
          />
          <SearchIcon size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-surface-500" />
        </div>
        {allTags.length > 0 && (
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => setSelectedTag(null)}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-all ${
                !selectedTag ? 'bg-primary-500/20 text-primary-400 border border-primary-500/30' : 'bg-surface-800/50 text-surface-400 border border-surface-700/30 hover:bg-surface-800'
              }`}
            >
              All
            </button>
            {allTags.slice(0, 6).map((tag) => (
              <button
                key={tag}
                onClick={() => setSelectedTag(selectedTag === tag ? null : tag)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-all ${
                  selectedTag === tag ? 'bg-primary-500/20 text-primary-400 border border-primary-500/30' : 'bg-surface-800/50 text-surface-400 border border-surface-700/30 hover:bg-surface-800'
                }`}
              >
                {tag}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Grid */}
      {isError ? (
        <div className="rounded-2xl bg-surface-800/40 border border-surface-700/25 p-10 text-center">
          <p className="text-surface-400 text-sm">Couldn't load the gallery. Please try again.</p>
          <button onClick={() => refetch()} className="btn-primary mt-4">
            Retry
          </button>
        </div>
      ) : isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {[1, 2, 3, 4, 5, 6].map((i) => <SkeletonCard key={i} />)}
        </div>
      ) : list.length === 0 ? (
        <EmptyState
          icon={<BotIcon size={24} />}
          title="No agents published yet"
          description={
            isAuthenticated
              ? 'The guest demo is not listed here for signed-in users. Load your own use case copy in one click: Support Hero, Research Analyst, Brief Writer and Code Reviewer with real tools, the ticket workflow with approval and Slack Notify, a linked eval suite, an A/B test and a budget cap.'
              : 'The gallery grows from the community. Publish an active agent from the Agents page and it will appear here.'
          }
          action={
            isAuthenticated ? (
              <div className="flex flex-wrap items-center justify-center gap-2">
                <button
                  type="button"
                  onClick={() => seedUsecase()}
                  disabled={seedingUsecase}
                  className="btn-primary inline-flex items-center gap-2"
                  data-testid="gallery-load-usecase"
                >
                  <RocketIcon size={15} />
                  {seedingUsecase ? 'Loading use case…' : 'Load use case demo'}
                </button>
                <Link to="/agents" className="btn-secondary inline-flex items-center gap-2">
                  Publish your first agent
                </Link>
              </div>
            ) : (
              <Link to="/login?redirect=/gallery" className="btn-primary inline-flex items-center gap-2">
                <LogInIcon size={15} />
                Sign in to publish an agent
              </Link>
            )
          }
        />
      ) : (
        <div>
          {filteredList.length === 0 && (
            <EmptyState
              icon={<SearchIcon size={24} />}
              title="No agents match that search"
              description="Try a different search or tag. The use case demo agents live in your own workspace copy, not in this gallery."
              action={
                <div className="flex flex-wrap items-center justify-center gap-2">
                  <button
                    type="button"
                    onClick={() => { setSearch(''); setSelectedTag(null) }}
                    className="btn-primary inline-flex items-center gap-2"
                  >
                    Clear search
                  </button>
                  {isAuthenticated && (
                    <button
                      type="button"
                      onClick={() => seedUsecase()}
                      disabled={seedingUsecase}
                      className="btn-secondary inline-flex items-center gap-2"
                      data-testid="gallery-load-usecase-nomatch"
                    >
                      {seedingUsecase ? 'Loading use case…' : 'Load use case demo'}
                    </button>
                  )}
                </div>
              }
            />
          )}
          {featured.length > 0 && (
            <div className="mb-8">
              <h3 className="text-xs font-semibold text-surface-500 uppercase tracking-wider mb-4 flex items-center gap-2">
                <span className="w-1.5 h-1.5 rounded-full bg-primary-400" />
                Featured
              </h3>
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {featured.map((agent) => (
                  <div
                    key={agent.id}
                    onClick={() => { setCloneError(''); setDetail(agent) }}
                    className="card group cursor-pointer flex flex-col"
                  >
                    <div className="flex items-start justify-between mb-3">
                      <div className="w-10 h-10 rounded-xl bg-surface-800/80 border border-surface-700/40 flex items-center justify-center">
                        <BotIcon size={18} className="text-primary-400" />
                      </div>
                      <div className="flex items-center gap-2">
                        <span className="text-[10px] bg-primary-500/10 text-primary-400 border border-primary-500/20 px-2 py-0.5 rounded-full">
                          Featured
                        </span>
                        {agent.clone_count != null && agent.clone_count > 0 && (
                          <span className="text-[10px] bg-primary-500/10 text-primary-400 border border-primary-500/20 px-2 py-0.5 rounded-full">
                            {agent.clone_count} clones
                          </span>
                        )}
                        <span className="text-[10px] text-surface-500 bg-surface-800/60 border border-surface-700/30 px-2 py-0.5 rounded-full">{agent.model_name}</span>
                      </div>
                    </div>
                    <h3 className="font-medium text-surface-100 group-hover:text-primary-300 transition-colors">
                      {agent.name}
                    </h3>
                    <p className="text-sm text-surface-500 mt-1 mb-4 line-clamp-2 flex-1">
                      {agent.description || 'No description'}
                    </p>
                    {agent.tags && agent.tags.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 mb-3">
                        {agent.tags.slice(0, 3).map((tag) => (
                          <span key={tag} className="px-2 py-0.5 rounded text-[10px] bg-surface-800/60 text-surface-400 border border-surface-700/25">
                            {tag}
                          </span>
                        ))}
                      </div>
                    )}
                    <div className="flex items-center justify-between">
                      <p className="text-xs text-surface-600">
                        @{agent.author_username} <span className="text-surface-700">·</span> {agent.workspace_name}
                      </p>
                      {/* Card button opens the detail modal so the
                          system prompt can be read first; the one Clone
                          button lives in the modal. */}
                      <button
                        onClick={(e) => { e.stopPropagation(); setCloneError(''); setDetail(agent) }}
                        className="btn-primary inline-flex items-center gap-1.5 !px-3 !py-1.5 !text-xs hover:opacity-90"
                      >
                        <EyeIcon size={12} />
                        View details
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Regular Agents */}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {regular.map((agent) => (
              <div
                key={agent.id}
                onClick={() => { setCloneError(''); setDetail(agent) }}
                className="card group cursor-pointer flex flex-col"
              >
                <div className="flex items-start justify-between mb-3">
                  <div className="w-10 h-10 rounded-xl bg-surface-800/80 border border-surface-700/40 flex items-center justify-center">
                    <BotIcon size={18} className="text-emerald-400" />
                  </div>
                  <div className="flex items-center gap-2">
                    {agent.clone_count != null && agent.clone_count > 0 && (
                      <span className="text-[10px] text-surface-500 bg-surface-800/60 border border-surface-700/30 px-2 py-0.5 rounded-full">
                        {agent.clone_count} clones
                      </span>
                    )}
                    <span className="text-[10px] text-surface-500 bg-surface-800/60 border border-surface-700/30 px-2 py-0.5 rounded-full">{agent.model_name}</span>
                  </div>
                </div>
                <h3 className="font-medium text-surface-100 group-hover:text-primary-300 transition-colors">
                  {agent.name}
                </h3>
                <p className="text-sm text-surface-500 mt-1 mb-4 line-clamp-2 flex-1">
                  {agent.description || 'No description'}
                </p>
                {agent.tags && agent.tags.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 mb-3">
                    {agent.tags.slice(0, 3).map((tag) => (
                      <span key={tag} className="px-2 py-0.5 rounded text-[10px] bg-surface-800/60 text-surface-400 border border-surface-700/25">
                        {tag}
                      </span>
                    ))}
                  </div>
                )}
                <div className="flex items-center justify-between">
                  <p className="text-xs text-surface-600">
                    @{agent.author_username} <span className="text-surface-700">·</span> {agent.workspace_name}
                  </p>
                  {/* Card button opens the detail modal so the
                      system prompt can be read first; the one Clone
                      button lives in the modal. */}
                  <button
                    onClick={(e) => { e.stopPropagation(); setCloneError(''); setDetail(agent) }}
                    className="btn-primary inline-flex items-center gap-1.5 !px-3 !py-1.5 !text-xs hover:opacity-90"
                  >
                    <EyeIcon size={12} />
                    View details
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Detail modal */}
      {detail && (
        <CreateModal
          title={detail.name}
          subtitle={`@${detail.author_username} · ${detail.workspace_name} · ${detail.model_name}`}
          wide
          onClose={() => setDetail(null)}
          footer={
            <>
              {isAuthenticated ? (
                <button
                  onClick={() => clone(detail.id)}
                  disabled={cloning}
                  className="btn-primary flex items-center justify-center gap-2"
                >
                  {cloning ? (
                    <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                  ) : (
                    <RocketIcon size={15} />
                  )}
                  Clone
                </button>
              ) : (
                <>
                  <button
                    onClick={() => setChatAgent({ id: detail.id, name: detail.name, description: detail.description ?? null, model_provider: detail.model_provider, model_name: detail.model_name })}
                    className="btn-primary text-white"
                    style={{ background: '#059669', color: '#ffffff' }}
                  >
                    <BotIcon size={15} />
                    Chat
                  </button>
                  <button
                    onClick={() => handleUse(detail)}
                    className="btn-primary flex items-center justify-center gap-2"
                  >
                    <LogInIcon size={15} />
                    Sign in to clone
                  </button>
                </>
              )}
              <button onClick={() => setDetail(null)} className="btn-secondary">
                Cancel
              </button>
            </>
          }
        >

            {detail.description && (
              <p className="text-sm text-surface-400 mt-3">{detail.description}</p>
            )}

            <div className="mt-4">
              <p className="text-xs font-medium text-surface-500 uppercase tracking-wider mb-1.5">System prompt</p>
              <pre className="text-xs text-surface-300 bg-surface-900/50 border border-surface-700/20 rounded-xl p-3 whitespace-pre-wrap break-words max-h-56 overflow-y-auto font-mono">
                {detail.system_prompt || 'No system prompt'}
              </pre>
            </div>

            {cloneError && (
              <div className="mt-4 px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                {cloneError}
              </div>
            )}

            {isAuthenticated && (
              <p className="text-[11px] text-surface-600 mt-3 text-center">
                Secrets and tool bindings stay in the original workspace. The clone arrives as a draft you review first.
              </p>
            )}
            {!isAuthenticated && !isLocalMode() && (
              <p className="text-[11px] text-surface-600 mt-3 text-center">
                Guest chat runs on the demo provider key - capped, no tools, nothing saved. Cloning needs an account.
              </p>
            )}
        </CreateModal>
      )}
      {chatAgent && <DemoChat agent={chatAgent} onClose={() => setChatAgent(null)} />}
    </div>
  )
}
