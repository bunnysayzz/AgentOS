import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftIcon, ChevronRightIcon, CodeIcon, EyeIcon, FileTextIcon, HistoryIcon, MessageSquareIcon, PlusIcon, RotateCcwIcon, SearchIcon, Trash2Icon } from '@/components/Icons'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { deletedWithUndo } from '@/utils/trash'
import api from '@/services/api'
import { fetchPrompts, isGraphQLUnauthenticatedError } from '@/services/graphql'
import { raceTransports } from '@/utils/raceTransports'
import { useIsGuest } from '@/utils/guest'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import PageHeader from '@/components/PageHeader'
import ItemIcon from '@/components/ItemIcon'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import RequireWorkspace from '@/components/RequireWorkspace'
import DraftReview from '@/components/DraftReview'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'

interface Prompt { id: string; name: string; slug: string; description?: string; current_version: number; labels?: { staging?: number; production?: number }; created_at: string }
interface Version { id: string; version: number; content: string; commit_message?: string; created_at: string }

// The slug is made from the name, never typed: same underscore style
// the backend falls back to when no slug is sent.
function slugifyPrompt(name: string): string {
  const slug = name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
  return slug || 'prompt'
}

export default function Prompts() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Prompts" description="Select a workspace to view prompts" wsId={wsId}>
      {(wsId) => <PromptsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function PromptsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const isGuest = useIsGuest()
  const { canWrite } = useWorkspaceRole(wsId)
  const [searchParams, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  // ?new=1 (dashboard CTA) opens the create form directly.
  useEffect(() => {
    if (searchParams.get('new') === '1') {
      if (isGuest) {
        navigate('/login?next=/prompts&reason=Creating+prompts+needs+an+account', { replace: true })
        return
      }
      setShowCreate(true)
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Entry point only - run once on mount.
  }, [])

  const [detailId, setDetailId] = useState<string | null>(null)
  const [viewVersion, setViewVersion] = useState<number | null>(null)
  const [showNewVersion, setShowNewVersion] = useState(false)
  const [newVersionContent, setNewVersionContent] = useState('')
  const [form, setForm] = useState({ name: '', slug: '', description: '', initial_content: '' })
  const [labelError, setLabelError] = useState('')

  // Same shape as the Dashboard stats query: GraphQL first (10s cap),
  // REST twin on a transport failure, no react-query retry. The list
  // used to sit on "Loading prompts…" for 15-19s: the GraphQL attempt
  // aborted at 10s on a cold backend, then the default 3 retries each
  // replayed the whole slow fetch with backoff before one finally
  // landed. The two transports race now, the REST twin starting once
  // GraphQL is proven slow (4s): warm loads cost nothing extra (the
  // primary lands first), cold loads cost one wake-up instead of two
  // sequential timeouts. One GraphQL attempt plus one REST attempt,
  // then the error card with Retry, bounds the worst case at ~20s
  // instead.
  const { data: prompts, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.prompts(wsId),
    queryFn: async () =>
      raceTransports(
        () => fetchPrompts({ workspaceId: wsId }),
        async () => {
          const res = await api.get(`/workspaces/${wsId}/prompts`, { timeout: 10_000 })
          return Array.isArray(res.data) ? res.data : []
        },
        { isFatalError: isGraphQLUnauthenticatedError },
      ),
    enabled: !!wsId,
    retry: false,
    staleTime: 30_000,
  })

  const { data: versions, isError: versionsError, isLoading: versionsLoading } = useQuery({
    queryKey: keys.promptVersions(detailId),
    queryFn: () => api.get(`/prompts/${detailId}/versions`).then((r) => r.data),
    enabled: !!detailId,
  })

  const list: Prompt[] = Array.isArray(prompts) ? prompts : []
  const filteredList = list.filter((p) => {
    const term = search.trim().toLowerCase()
    return !term || `${p.name} ${p.slug} ${p.description || ''}`.toLowerCase().includes(term)
  })
  const vers: Version[] = Array.isArray(versions) ? versions : []

  const detailPrompt = detailId ? list.find((x) => x.id === detailId) : undefined

  // Current version body: the detail page never showed it before, only the
  // version list (commit messages) and the render box. Fetch the current
  // version explicitly so the template itself is visible.
  const { data: currentVersion, isError: currentVersionError, isFetching: currentVersionFetching } = useQuery({
    queryKey: keys.promptVersionCurrent(detailId, detailPrompt?.current_version),
    queryFn: () => api.get(`/prompts/${detailId}/versions/${detailPrompt?.current_version}`).then((r) => r.data),
    enabled: !!detailId && !!detailPrompt,
  })

  const { data: versionContent } = useQuery({
    queryKey: keys.promptVersion(detailId, viewVersion),
    queryFn: () => api.get(`/prompts/${detailId}/versions/${viewVersion}`).then((r) => r.data),
    enabled: !!detailId && viewVersion !== null,
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post(`/workspaces/${wsId}/prompts`, d).then((r) => r.data),
    onSuccess: (created, d) => {
      // New prompt shows in the list at once, same pattern as the
      // workspace create (#218); the invalidate below still refetches
      // so the server stays the source of truth.
      if (created?.id) {
        const row: Prompt = {
          id: String(created.id),
          name: String(created.name ?? d.name),
          slug: String(created.slug ?? d.slug ?? ''),
          description: (created.description as string | undefined) ?? d.description,
          current_version: typeof created.current_version === 'number' ? created.current_version : 1,
          created_at: typeof created.created_at === 'string' ? created.created_at : new Date().toISOString(),
        }
        qc.setQueryData<Prompt[]>(keys.prompts(wsId), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((p) => p.id === row.id) ? list : [...list, row]
        })
      }
      qc.invalidateQueries({ queryKey: keys.prompts(wsId) }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); setShowCreate(false); setForm({ name: '', slug: '', description: '', initial_content: '' })
    },
  })

  // A publish, a direct new version, and a rollback all move the
  // current version. Write that into the list cache from the
  // mutation response at once (#518): the header reads
  // current_version from the list, and invalidating alone left it
  // on the old version until the list refetch landed, while the
  // version history already showed the new one. Callers still
  // invalidate so the server stays the source of truth.
  const noteCurrentVersion = (promptId: string, version: unknown, row?: Version) => {
    if (typeof version !== 'number') return
    qc.setQueryData<Prompt[]>(keys.prompts(wsId), (old) =>
      Array.isArray(old)
        ? old.map((x) => (x.id === promptId ? { ...x, current_version: version } : x))
        : old,
    )
    if (row && typeof row.version === 'number') {
      qc.setQueryData<Version[]>(keys.promptVersions(promptId), (old) => {
        const list = Array.isArray(old) ? old : []
        return list.some((v) => v.version === row.version)
          ? list.map((v) => (v.version === row.version ? { ...v, ...row } : v))
          : [row, ...list]
      })
      // Seed the version body caches too (#532): moving the header
      // to v2 while its content query was still in flight rendered
      // "no content yet" over a version that had content.
      if (typeof row.content === 'string') {
        qc.setQueryData(keys.promptVersionCurrent(promptId, row.version), row)
        qc.setQueryData(keys.promptVersion(promptId, row.version), row)
      }
    }
  }

  // Mark stale without refetching (#532): the caches above already
  // hold the new version, and an immediate refetch that lands
  // before the server list catches up overwrites the seeded row,
  // which is exactly the history lag. Next mount reconciles.
  const markPromptStale = (promptId: string | null) => {
    qc.invalidateQueries({ queryKey: keys.promptVersions(promptId), refetchType: 'none' })
    qc.invalidateQueries({ queryKey: keys.prompts(wsId), refetchType: 'none' })
  }

  const { mutate: createVersion } = useMutation({
    mutationFn: (content: string) => api.post(`/prompts/${detailId}/versions`, { content }).then((r) => r.data),
    onSuccess: (created, content) => {
      if (detailId) {
        noteCurrentVersion(detailId, created?.version, {
          id: String(created?.id ?? `v${created?.version}`),
          version: created?.version,
          content: typeof created?.content === 'string' ? created.content : content,
          commit_message: created?.commit_message,
          created_at: created?.created_at ?? new Date().toISOString(),
        })
      }
      markPromptStale(detailId)
      setViewVersion(null)
      toast.success('New version created', created?.version ? `v${created.version} is now current.` : undefined)
    },
    onError: (err: unknown) => toast.error('Could not create version', apiErrorMessage(err)),
  })

  // Promotion labels (#502): one click moves staging/production to a
  // version, one click rolls the label back. No new version either way.
  const { mutate: promoteLabel, isPending: promotingLabel, variables: promotingVars } = useMutation({
    mutationFn: (d: { label: 'staging' | 'production'; version: number }) =>
      api.post(`/prompts/${detailId}/labels`, d).then((r) => r.data),
    onSuccess: (data, d) => {
      setLabelError('')
      if (detailId) {
        qc.setQueryData<Prompt[]>(keys.prompts(wsId), (old) =>
          Array.isArray(old)
            ? old.map((x) => (x.id === detailId
              ? { ...x, labels: data?.labels ?? { ...(x.labels || {}), [d.label]: d.version } }
              : x))
            : old,
        )
      }
      qc.invalidateQueries({ queryKey: keys.prompts(wsId) })
      toast.success(`Promoted to ${d.label}`, `v${d.version} now serves ${d.label}.`)
    },
    onError: (err: unknown) => {
      const message = apiErrorMessage(err)
      setLabelError(message)
      toast.error('Could not promote version', message)
    },
  })
  const { mutate: rollbackLabel, isPending: rollingBackLabel } = useMutation({
    mutationFn: (label: 'staging' | 'production') =>
      api.post(`/prompts/${detailId}/labels/${label}/rollback`).then((r) => r.data),
    onSuccess: (data, label) => {
      setLabelError('')
      if (detailId && data?.labels) {
        qc.setQueryData<Prompt[]>(keys.prompts(wsId), (old) =>
          Array.isArray(old)
            ? old.map((x) => (x.id === detailId ? { ...x, labels: data.labels } : x))
            : old,
        )
      }
      qc.invalidateQueries({ queryKey: keys.prompts(wsId) })
      const target = data?.labels?.[label]
      toast.success(`Rolled back ${label}`, target != null ? `${label} now serves v${target}.` : undefined)
    },
    // No previous version is a real answer, not a silent no-op
    // (#537): say it inline by the label chips and in a toast.
    onError: (err: unknown, label) => {
      const message = apiErrorMessage(err, `No previous ${label} version to roll back to.`)
      setLabelError(message)
      toast.error('Could not roll back label', message)
    },
  })

  const { mutate: rollback, isPending: rollingBack } = useMutation({
    mutationFn: (version: number) => api.post(`/prompts/${detailId}/rollback/${version}`).then((r) => r.data),
    onSuccess: (created, version) => {
      // Rollback creates a new version with the old content, so the
      // response version is the new current one. Seed its content
      // from the restored row when the response omits it.
      if (detailId) {
        const restored = vers.find((v) => v.version === version)
        noteCurrentVersion(detailId, created?.version, {
          id: String(created?.id ?? `v${created?.version}`),
          version: created?.version,
          content: typeof created?.content === 'string' ? created.content : restored?.content ?? '',
          commit_message: created?.commit_message ?? `Restored v${version}`,
          created_at: created?.created_at ?? new Date().toISOString(),
        })
      }
      markPromptStale(detailId)
      setViewVersion(null)
      toast.success('Version restored', created?.version ? `v${version} is live again as v${created.version}.` : undefined)
    },
    onError: (err: unknown) => toast.error('Could not restore version', apiErrorMessage(err)),
  })

  // Delete to Trash (#490): the endpoint existed, the page never
  // called it, so a prompt could not be cleaned up anywhere.
  const { mutate: deletePrompt, isPending: deletingPrompt } = useMutation({
    mutationFn: (prompt: Prompt) => api.delete(`/prompts/${prompt.id}`).then((r) => r.data),
    // Optimistic (#532): the row leaves at once, not when the
    // delete and its refetch both land on a slow backend.
    onMutate: async (prompt) => {
      await qc.cancelQueries({ queryKey: keys.prompts(wsId) })
      const previous = qc.getQueryData<Prompt[]>(keys.prompts(wsId))
      qc.setQueryData<Prompt[]>(keys.prompts(wsId), (old) =>
        Array.isArray(old) ? old.filter((x) => x.id !== prompt.id) : old,
      )
      return { previous }
    },
    onSuccess: (_data, prompt) => {
      qc.invalidateQueries({ queryKey: keys.prompts(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      if (detailId === prompt.id) setDetailId(null)
      deletedWithUndo({
        workspaceId: wsId, type: 'prompt', id: prompt.id,
        title: 'Prompt moved to trash',
        message: `"${prompt.name}" can be restored from Trash.`,
        onRestored: () => {
          qc.invalidateQueries({ queryKey: keys.prompts(wsId) })
          qc.invalidateQueries({ queryKey: keys.trash(wsId) })
        },
      })
    },
    onError: (err: unknown, _prompt, context) => {
      if (context?.previous) qc.setQueryData(keys.prompts(wsId), context.previous)
      toast.error('Could not delete prompt', apiErrorMessage(err))
    },
  })
  const confirmDeletePrompt = (prompt: Prompt) =>
    confirm.danger(
      'Delete prompt?',
      `Delete "${prompt.name}"? It moves to Trash and can be restored there.`,
      async () => deletePrompt(prompt),
      'Delete prompt',
    )

  const [renderVars, setRenderVars] = useState('{\n  "role": "expert"\n}')
  const [renderResult, setRenderResult] = useState<string | null>(null)
  const [renderError, setRenderError] = useState<string | null>(null)

  // A render result belongs to the open prompt, not the next one.
  useEffect(() => { setRenderResult(null); setRenderError(null) }, [detailId])

  const { mutate: renderPrompt, isPending: rendering } = useMutation({
    mutationFn: () => api.post(`/prompts/${detailId}/render`, JSON.parse(renderVars)).then((r) => r.data),
    onSuccess: (data) => {
      setRenderError(null)
      // The API returns { content, prompt_id, version }; there is no
      // `rendered` key. Reading data.rendered used to fall through to a
      // raw JSON dump instead of the rendered text.
      const text = typeof data === 'string' ? data : data.content ?? data.rendered
      setRenderResult(typeof text === 'string' ? text : JSON.stringify(data))
    },
    onError: (err: unknown) => {
      setRenderResult(null)
      const axiosErr = err as { response?: { data?: { detail?: string } }; message?: string }
      setRenderError(axiosErr.response?.data?.detail || axiosErr.message || 'Render failed')
    },
  })



  if (detailId) {
    const p = detailPrompt
    if (!p) return <div className="space-y-4"><button onClick={() => setDetailId(null)} className="text-primary-400">&larr; Back</button><p>Not found</p></div>

    if (viewVersion !== null && versionContent) {
      return (
        <div className="space-y-6">
          <button onClick={() => setViewVersion(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200"><ArrowLeftIcon size={14} />Back to versions</button>
          <h1 className="text-xl font-bold">v{viewVersion}: {p.name}</h1>
          <div className="glass-panel p-5">
            <pre className="text-sm text-surface-300 whitespace-pre-wrap font-mono">{versionContent.content || '(empty)'}</pre>
          </div>
          {!isGuest && canWrite && viewVersion !== p.current_version && (
            <button onClick={() => rollback(viewVersion)} disabled={rollingBack} className="btn-secondary flex items-center gap-2 text-sm"><RotateCcwIcon size={14} />{rollingBack ? 'Restoring...' : 'Restore this version'}</button>
          )}
        </div>
      )
    }

    return (
      <div className="space-y-6">
        <button onClick={() => setDetailId(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200"><ArrowLeftIcon size={14} />Back</button>
        <div className="flex items-start justify-between">
          <div><h1 className="text-2xl font-bold">{p.name}</h1><p className="text-surface-400 text-sm mt-1">{p.description || p.slug}</p></div>
          <div className="flex items-center gap-2 flex-wrap">
            <span className="chip">v{p.current_version}</span>
            {(['staging', 'production'] as const).map((label) => (
              <span key={label} className="chip" data-testid={`prompt-label-${label}`}>
                {`${label}: ${p.labels?.[label] != null ? `v${p.labels[label]}` : 'not set'}`}
                {!isGuest && canWrite && p.labels?.[label] != null && (
                  <button
                    type="button"
                    className="ml-1.5 text-amber-400 hover:text-amber-300"
                    disabled={rollingBackLabel}
                    onClick={() => rollbackLabel(label)}
                  >
                    Roll back
                  </button>
                )}
              </span>
            ))}
            {!isGuest && canWrite && (
              <button
                type="button"
                onClick={() => confirmDeletePrompt(p)}
                disabled={deletingPrompt}
                className="btn-secondary flex items-center gap-2 text-sm text-red-400 hover:text-red-300"
                data-testid="prompt-delete"
              >
                <Trash2Icon size={14} /> {deletingPrompt ? 'Deleting…' : 'Delete'}
              </button>
            )}
          </div>
        </div>
        {labelError && (
          <p role="alert" data-testid="prompt-label-error" className="text-sm text-red-300 rounded-xl border border-red-500/30 bg-red-500/5 px-4 py-3">{labelError}</p>
        )}
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium flex items-center gap-2"><FileTextIcon size={16} /> Current Version (v{p.current_version})</h3>
          </div>
          {currentVersion?.content || vers.find((v) => v.version === p.current_version)?.content ? (
            <pre className="text-sm text-surface-200 whitespace-pre-wrap font-mono">{currentVersion?.content || vers.find((v) => v.version === p.current_version)?.content}</pre>
          ) : currentVersionError && vers.length === 0 ? (
            <p className="text-sm text-red-400">Could not load the prompt content. Try going back and opening it again.</p>
          ) : currentVersionFetching || !vers.some((v) => v.version === p.current_version) ? (
            <p className="text-sm text-surface-400" aria-busy="true">Loading v{p.current_version} content...</p>
          ) : currentVersion || vers.length > 0 ? (
            <p className="text-sm text-surface-400">This prompt version has no content yet.</p>
          ) : (
            <p className="text-sm text-surface-400">Loading content...</p>
          )}
        </div>
        {!isGuest && canWrite && <DraftReview
          title="Draft next version"
          draftPath={`/prompts/${p.id}/draft`}
          fields={[
            { key: 'content', label: 'Prompt content', type: 'textarea' },
            { key: 'commit_message', label: 'Version note' },
          ]}
          onPublished={(published, publishedFields) => {
            const version = published?.current_version ?? published?.version
            noteCurrentVersion(p.id, version, typeof version === 'number' ? {
              id: `v${version}`,
              version,
              content: typeof publishedFields?.content === 'string' ? publishedFields.content : '',
              commit_message: typeof publishedFields?.commit_message === 'string' && publishedFields.commit_message
                ? publishedFields.commit_message
                : 'Published from draft',
              created_at: new Date().toISOString(),
            } : undefined)
            markPromptStale(p.id)
          }}
        />}
        <div className="glass-panel p-5">
          <div className="flex items-center justify-between mb-3">
            <h3 className="font-medium flex items-center gap-2"><HistoryIcon size={16} />Version History</h3>
          </div>
          {versionsError ? (
            <p className="text-sm text-red-400">Could not load version history. Try going back and opening it again.</p>
          ) : versionsLoading ? (
            <p className="text-sm text-surface-400" aria-busy="true">Loading version history…</p>
          ) : vers.length === 0 ? (
            <p className="text-sm text-surface-400">
              {p.current_version > 0
                ? `Version history did not return v${p.current_version}. Go back and open this prompt again.`
                : 'No versions yet.'}
            </p>
          ) : null}
          <div className="space-y-2">
            {vers.map((v) => (
              <div key={v.id} onClick={() => setViewVersion(v.version)} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50 hover:bg-surface-800 cursor-pointer transition-all">
                <div className="flex items-center gap-3">
                  <span className={cn('w-7 h-7 rounded-lg flex items-center justify-center text-xs font-bold', v.version === p.current_version ? 'bg-primary-500/20 text-primary-400' : 'bg-surface-700 text-surface-400')}>v{v.version}</span>
                  <span className="text-sm">{v.commit_message || `Version ${v.version}`}</span>
                  {p.labels?.staging === v.version && <span className="chip text-[10px]">staging</span>}
                  {p.labels?.production === v.version && <span className="chip text-[10px]">production</span>}
                </div>
                <div className="flex items-center gap-1 flex-wrap">
                  {!isGuest && canWrite && p.labels?.staging !== v.version && (
                    <button
                      onClick={(e) => { e.stopPropagation(); promoteLabel({ label: 'staging', version: v.version }) }}
                      disabled={promotingLabel && promotingVars?.label === 'staging' && promotingVars?.version === v.version}
                      className="px-2.5 py-1.5 rounded-lg text-xs font-medium text-sky-400 hover:bg-sky-500/10 transition-all"
                    >
                      Promote to staging
                    </button>
                  )}
                  {!isGuest && canWrite && p.labels?.production !== v.version && (
                    <button
                      onClick={(e) => { e.stopPropagation(); promoteLabel({ label: 'production', version: v.version }) }}
                      disabled={promotingLabel && promotingVars?.label === 'production' && promotingVars?.version === v.version}
                      className="px-2.5 py-1.5 rounded-lg text-xs font-medium text-emerald-400 hover:bg-emerald-500/10 transition-all"
                    >
                      Promote to production
                    </button>
                  )}
                  {!isGuest && canWrite && v.version !== p.current_version && (
                    <button
                      onClick={(e) => { e.stopPropagation(); rollback(v.version) }}
                      className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium text-amber-400 hover:bg-amber-500/10 transition-all"
                    >
                      <RotateCcwIcon size={12} />
                      Restore this version
                    </button>
                  )}
                  <EyeIcon size={14} className="text-surface-500" />
                </div>
              </div>
            ))}
          </div>
          {!isGuest && canWrite && <button onClick={() => { setNewVersionContent(''); setShowNewVersion(true) }} className="btn-secondary mt-3 w-full text-sm">+ New Version</button>}
          {showNewVersion && (
            <CreateModal
              title="New Version"
              subtitle="Write the new prompt content. It becomes the next version."
              onClose={() => setShowNewVersion(false)}
              footer={
                <>
                  <button onClick={() => setShowNewVersion(false)} className="btn-secondary">Cancel</button>
                  <button
                    onClick={() => { createVersion(newVersionContent); setShowNewVersion(false) }}
                    disabled={!newVersionContent.trim()}
                    className="btn-primary"
                  >
                    Create version
                  </button>
                </>
              }
            >
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Content</label>
                <textarea
                  value={newVersionContent}
                  onChange={(e) => setNewVersionContent(e.target.value)}
                  placeholder="You are a {{role}} assistant..."
                  className="input-field min-h-[160px] resize-none font-mono text-sm"
                  rows={8}
                  autoFocus
                />
              </div>
            </CreateModal>
          )}
        </div>

        {isGuest && (
          <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
            Read-only demo prompt. <Link to="/login?next=/prompts&reason=Editing+prompts+needs+an+account" className="text-primary-400 hover:underline">Sign in</Link> to edit, version, or render your own prompts.
          </p>
        )}
        {/* Render Prompt */}
        {!isGuest && <div className="glass-panel p-5">
          <h3 className="font-medium mb-3 flex items-center gap-2"><CodeIcon size={16} /> Render Prompt</h3>
          <div className="space-y-3">
            <div>
              <label className="block text-xs font-medium text-surface-400 mb-1">Variables (JSON)</label>
              <textarea
                value={renderVars}
                onChange={(e) => setRenderVars(e.target.value)}
                className="input-field min-h-[80px] resize-none font-mono text-xs"
                rows={4}
              />
            </div>
            <button onClick={() => { setRenderError(null); renderPrompt() }} disabled={rendering} className="btn-primary flex items-center gap-2 text-sm">
              {rendering ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CodeIcon size={14} />}
              Render
            </button>
            {renderError && (
              <div className="mt-3 p-5 rounded-2xl bg-red-500/10 border border-red-500/30">
                <p className="text-xs text-red-400 mb-1">Render failed</p>
                <p className="text-sm text-red-300">{renderError}</p>
              </div>
            )}
            {renderResult && (
              <div className="mt-3 p-5 rounded-2xl bg-surface-800/50 border border-surface-700/30">
                <p className="text-xs text-surface-400 mb-2">Rendered Output</p>
                <pre className="text-sm text-surface-200 whitespace-pre-wrap font-mono">{renderResult}</pre>
              </div>
            )}
          </div>
        </div>}
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Prompt Registry"
        subtitle={isError ? undefined : isLoading ? 'Loading prompts…' : `${list.length} prompt${list.length !== 1 ? 's' : ''}`}
        actions={isGuest ? (<Link to="/login?next=/prompts&reason=Creating+prompts+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating prompts needs an account"><PlusIcon size={16} />Sign in to create</Link>) : canWrite ? (<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Prompt</button>) : undefined}
      />
      {isError && list.length > 0 && <StaleBadge onRetry={refetch} />}
      <div className="relative max-w-sm">
        <SearchIcon size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-surface-500" />
        <input type="text" placeholder="Search prompts..." value={search} onChange={(e) => setSearch(e.target.value)} className="input-field pl-9 py-2 text-sm" aria-label="Search prompts" />
      </div>
      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : isError && list.length === 0 ? (
        <ListErrorCard title="Could not load prompts" error={error} onRetry={refetch} />
      ) : filteredList.length === 0 ? (
        <EmptyState
          icon={<MessageSquareIcon size={24} />}
          title={list.length === 0 ? 'No prompts yet' : 'No matching prompts'}
          description={list.length === 0 ? 'Create your first prompt template' : 'Nothing matches that search. Try a different word.'}
          action={isGuest ? (<Link to="/login?next=/prompts&reason=Creating+prompts+needs+an+account" className="btn-primary">Sign in to create</Link>) : canWrite ? (<button onClick={() => setShowCreate(true)} className="btn-primary">Create Prompt</button>) : undefined}
        />
      ) : (
        <div className="grid gap-3">{filteredList.map((p) => (
          <div key={p.id} onClick={() => setDetailId(p.id)} className="card flex items-center justify-between group cursor-pointer">
            <div className="flex items-center gap-4">
              <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-amber-500/20 to-amber-600/20 border border-amber-500/10 flex items-center justify-center"><ItemIcon kind="prompt" name={p.name} category={p.slug} description={p.description} size={18} className="text-amber-400" /></div>
              <div className="min-w-0"><p className="font-medium truncate group-hover:text-amber-400 transition-colors">{p.name}</p><p className="text-xs text-surface-500">/{p.slug} · v{p.current_version}</p></div>
            </div>
            <div className="flex items-center gap-1 flex-shrink-0">
              {!isGuest && canWrite && (
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); confirmDeletePrompt(p) }}
                  disabled={deletingPrompt}
                  className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                  title="Delete prompt"
                  aria-label={`Delete prompt ${p.name}`}
                  data-testid={`prompt-delete-${p.id}`}
                >
                  <Trash2Icon size={14} />
                </button>
              )}
              <ChevronRightIcon size={16} className="text-surface-500 opacity-0 group-hover:opacity-100 transition-opacity" />
            </div>
          </div>
        ))}</div>
      )}
      {showCreate && !isGuest && canWrite && (
        <CreateModal
          title="Create Prompt"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary">Cancel</button>
              <button onClick={() => create({ ...form, slug: slugifyPrompt(form.name) })} disabled={!form.name.trim() || creating} className="btn-primary flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Create</>}
              </button>
            </>
          }
        >
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="My Prompt" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" />{form.name.trim() && <p className="text-xs text-surface-500 mt-1">Saved as /{slugifyPrompt(form.name)}. The slug is made from the name.</p>}</div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Initial Content</label><textarea placeholder="You are a {{role}} assistant..." value={form.initial_content} onChange={(e) => setForm({ ...form, initial_content: e.target.value })} className="input-field min-h-[100px] resize-none font-mono text-sm" rows={4} /></div>
        </CreateModal>
      )}
    </div>
  )
}
