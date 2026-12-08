import { useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { GlobeIcon, LockIcon, PlusIcon, RocketIcon, SettingsIcon, UsersIcon } from '@/components/Icons'
import api from '@/services/api'
import { useWorkspaces, type WorkspaceListItem } from '@/api/workspaces'
import { toast } from '@/stores/toastStore'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useIsGuest } from '@/utils/guest'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import type { DemoWorkspace } from '@/services/demo'
import { apiErrorDetail, apiErrorStatus, errorMessage } from '../utils/apiError'
import { keys } from '@/api/keys'

/** The public demo workspace card: same for guests and signed-in users.
 * Signed-in users are not members of it (the backend allows them to
 * read it, never to write), so it always carries the read-only chip. */
function DemoWorkspaceCard({ demoWorkspace }: { demoWorkspace: DemoWorkspace }) {
  const setSelectedWorkspace = useWorkspaceStore((s) => s.setSelectedWorkspace)
  return (
    <Link
      to={`/workspaces/${demoWorkspace.id}`}
      className="card flex items-center justify-between group"
      onClick={() => setSelectedWorkspace(demoWorkspace.id)}
    >
      <div className="flex items-center gap-4 min-w-0">
        <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-emerald-500/20 to-emerald-600/20 border border-emerald-500/10 flex items-center justify-center flex-shrink-0">
          <RocketIcon size={18} className="text-emerald-400" />
        </div>
        <div className="min-w-0">
          <p className="font-medium truncate group-hover:text-primary-400 transition-colors">
            {demoWorkspace.name}
            <span className="ml-2 chip">Read-only demo</span>
          </p>
          <p className="text-sm text-surface-500 truncate">
            {demoWorkspace.counts?.agents ?? 0} agents · {demoWorkspace.counts?.workflows ?? 0} workflows ·{' '}
            {demoWorkspace.counts?.prompts ?? 0} prompts · {demoWorkspace.counts?.tools ?? 0} tools
          </p>
        </div>
      </div>
      <span className="text-xs text-surface-500 flex-shrink-0">resets hourly</span>
    </Link>
  )
}

export default function Workspaces() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const isGuest = useIsGuest()
  const setSelectedWorkspace = useWorkspaceStore((s) => s.setSelectedWorkspace)
  const [showCreate, setShowCreate] = useState(false)
  const [searchParams, setSearchParams] = useSearchParams()
  // ?new=1 (dashboard CTA) opens the create form directly.
  useEffect(() => {
    if (searchParams.get('new') === '1') {
      openCreate()
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Entry point only - run once on mount.
  }, [])

  const [form, setForm] = useState({ name: '', description: '' })

  const { mutate: seedDemo, isPending: seeding } = useMutation({
    mutationFn: () => api.post('/demo/seed').then((r) => r.data),
    onSuccess: (data: { id: string; name: string }) => {
      queryClient.invalidateQueries({ queryKey: keys.workspaces })
      queryClient.invalidateQueries({ queryKey: keys.dashboardStats() })
      for (const key of ['agents', 'workflows', 'prompts', 'tools', 'memory', 'secrets', 'artifacts']) {
        queryClient.invalidateQueries({ queryKey: keys.domainInWorkspace(key, data.id) })
        queryClient.invalidateQueries({ queryKey: keys.domain(key) })
      }
      setSelectedWorkspace(data.id)
      navigate(`/workspaces/${data.id}`)
    },
    onError: (err) => {
      if (apiErrorStatus(err) === 401) {
        toast.error(
          'Sign in to load the demo workspace',
          'The demo workspace needs an account. Sign in and try again.',
        )
        navigate('/login?redirect=/workspaces')
      } else {
        toast.error(
          'Could not load the demo workspace',
          apiErrorDetail(err) || errorMessage(err) || 'Please try again.',
        )
      }
    },
  })

  const { data: workspaces, isLoading, isError, refetch } = useWorkspaces()

  // Guests see exactly one workspace: the public demo workspace
  // (auto-seeded server-side). No empty state, no dead button. A
  // signed-in user never sees the demo card: the demo is guest-only,
  // so the hook never fetches it for them and this page lists only
  // their own workspaces.
  const { data: demoWorkspace, isLoading: demoLoading } = useDemoWorkspace()

  // A failed create used to die silently: no spinner that stuck, no
  // error, the dialog just sat there with the user wondering. The
  // failure (quota, network, validation) now shows in the dialog so
  // the user can retry or close.
  const [createError, setCreateError] = useState<string | null>(null)
  // The dialog's transient state is cleared on every open and close, so
  // a failed attempt never leaks a stale error into the next open: the
  // dialog renders the same fields, same way, every time it opens.
  const openCreate = () => {
    setCreateError(null)
    setShowCreate(true)
  }
  const closeCreate = () => {
    setCreateError(null)
    setShowCreate(false)
  }

  const { mutate: createWorkspace, isPending: creating } = useMutation({
    mutationFn: (data: { name: string; description: string }) =>
      api.post('/workspaces/', data).then((r) => r.data),
    onSuccess: (data) => {
      // The list must show the new workspace at once, not when the
      // refetch happens to land: on a slow dyno the refetch can lag
      // or fail, and the create used to look like a silent failure
      // (no toast, no new row) until a manual reload. Append the
      // created row to the cache now; the invalidate below still
      // refetches so the server stays the source of truth.
      if (data?.id) {
        const created: WorkspaceListItem = {
          id: String(data.id),
          name: String(data.name ?? form.name),
          slug: typeof data.slug === 'string' ? data.slug : '',
          description: (data.description as string | null) ?? null,
          is_personal: false,
          role: 'owner',
          created_at: typeof data.created_at === 'string' ? data.created_at : undefined,
          is_demo: false,
          member_count: 1,
        }
        queryClient.setQueryData<WorkspaceListItem[]>(keys.workspaces, (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((ws) => ws.id === created.id) ? list : [...list, created]
        })
      }
      queryClient.invalidateQueries({ queryKey: keys.workspaces })
      toast.success('Workspace created', `"${data?.name ?? form.name}" is ready.`)
      setCreateError(null)
      setShowCreate(false)
      setForm({ name: '', description: '' })
    },
    onError: (err) => {
      setCreateError(
        apiErrorDetail(err) || errorMessage(err) || 'Could not create the workspace. Please try again.',
      )
    },
  })

  const list: WorkspaceListItem[] = Array.isArray(workspaces) ? workspaces : []
  // The public demo workspace has its own card above. The backend now
  // filters it out of this membership list, but never render it twice:
  // a stale row reaching the frontend used to show a second bare
  // "Demo Workspace" entry with no counts. Belt and braces.
  const ownList = demoWorkspace?.id
    ? list.filter((ws) => ws.id !== demoWorkspace.id)
    : list
  // The heading counts every card actually listed. The demo card is
  // guest-only, so for a signed-in user this is just their own list.
  const shownCount = ownList.length

  return (
    <div className="space-y-6">
      <PageHeader
        title="Workspaces"
        subtitle={isGuest ? 'One public demo workspace - read-only, resets hourly' : `${shownCount} workspace${shownCount !== 1 ? 's' : ''}`}
        actions={isGuest ? (
          <Link to="/login?next=/workspaces&reason=Workspace+creation+needs+an+account" className="btn-primary flex items-center gap-2" title="Workspace creation needs an account">
            <PlusIcon size={16} />
            New Workspace
          </Link>
        ) : (
          <button onClick={openCreate} className="btn-primary flex items-center gap-2">
            <PlusIcon size={16} />
            New Workspace
          </button>
        )}
      />

      {/* Workspace list */}
      {!isGuest && isError && ownList.length > 0 && <StaleBadge onRetry={refetch} />}
      <div className="grid gap-3">
        {isGuest ? (
          demoLoading ? (
            Array.from({ length: 1 }).map((_, i) => (
              <div key={i} className="card animate-pulse">
                <div className="h-5 w-48 bg-surface-800 rounded mb-2" />
                <div className="h-4 w-72 bg-surface-800 rounded" />
              </div>
            ))
          ) : demoWorkspace?.id ? (
            <DemoWorkspaceCard demoWorkspace={demoWorkspace} />
          ) : (
            <div className="glass-panel p-12 text-center">
              <GlobeIcon className="w-12 h-12 text-surface-600 mx-auto mb-3" />
              <h3 className="text-lg font-medium text-surface-400">Demo workspace is not available</h3>
              <p className="text-sm text-surface-500 mt-1 mb-4">Demo mode may be turned off on this instance. Sign in to see your own workspaces.</p>
              <Link to="/login?next=/workspaces" className="btn-primary inline-flex items-center gap-2">
                Sign in
              </Link>
            </div>
          )
        ) : isLoading ? (
          [1, 2, 3].map((i) => <SkeletonCard key={i} />)
        ) : isError && ownList.length === 0 ? (
          <ListErrorCard title="Could not load workspaces" onRetry={refetch} />
        ) : ownList.length === 0 ? (
          <EmptyState
            icon={<GlobeIcon size={24} />}
            title="No workspaces yet"
            description="Create your first workspace - or load a pre-built demo to explore AgentOS in action."
            action={
              <div className="flex flex-wrap items-center justify-center gap-3">
                <button
                  onClick={() => seedDemo()}
                  disabled={seeding}
                  className="btn-primary flex items-center gap-2"
                >
                  {seeding ? (
                    <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                  ) : (
                    <RocketIcon size={16} />
                  )}
                  {seeding ? 'Loading demo…' : 'Load demo workspace'}
                </button>
                <button onClick={openCreate} className="btn-secondary flex items-center gap-2">
                  <PlusIcon size={16} />
                  Create Workspace
                </button>
              </div>
            }
          />
        ) : (
          <>
            {ownList.map((ws) => (
              <Link
                key={ws.id}
                to={`/workspaces/${ws.id}`}
                className="card flex items-center justify-between group"
              >
              <div className="flex items-center gap-4 min-w-0">
                <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/20 to-primary-600/20 border border-primary-500/10 flex items-center justify-center flex-shrink-0">
                  {ws.is_personal ? <LockIcon size={18} className="text-primary-400" /> : <UsersIcon size={18} className="text-primary-400" />}
                </div>
                <div className="min-w-0">
                  <p className="font-medium truncate group-hover:text-primary-400 transition-colors">
                    {ws.name}
                  </p>
                  <p className="text-sm text-surface-500 truncate">
                    {/* A row with no slug must never render "/undefined":
                        a missing slug used to leak through as a literal
                        string in the subtitle. */}
                    {ws.description || (ws.slug ? `/${ws.slug}` : '')}
                    {ws.role && (
                      <span className="ml-2 chip">
                        {ws.role.charAt(0).toUpperCase() + ws.role.slice(1)}
                      </span>
                    )}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-1 flex-shrink-0 opacity-0 group-hover:opacity-100 transition-opacity">
                <span className="w-8 h-8 rounded-lg flex items-center justify-center hover:bg-surface-700 text-surface-500 hover:text-surface-300 transition-all">
                  <SettingsIcon size={15} />
                </span>
              </div>
            </Link>
          ))}
          </>
        )}
      </div>

      {/* Create Modal - signed-in users only; guests get the login link above */}
      {showCreate && !isGuest && (
        <CreateModal
          title="Create Workspace"
          onClose={closeCreate}
          footer={
            <>
              <button
                onClick={closeCreate}
                className="btn-secondary flex-1"
              >
                Cancel
              </button>
              <button
                onClick={() => { setCreateError(null); createWorkspace(form) }}
                disabled={!form.name.trim() || creating}
                className="btn-primary flex-1 flex items-center justify-center gap-2"
              >
                {creating ? (
                  <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                ) : (
                  <PlusIcon size={16} />
                )}
                Create
              </button>
            </>
          }
        >
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label>
                <input
                  type="text"
                  placeholder="My Workspace"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                  className="input-field"
                  required
                />
              </div>
              <div>
                <label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label>
                <textarea
                  placeholder="What's this workspace for?"
                  value={form.description}
                  onChange={(e) => setForm({ ...form, description: e.target.value })}
                  className="input-field min-h-[80px] resize-none"
                  rows={3}
                />
              </div>
              {createError && (
                <div role="alert" className="px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm">
                  {createError}
                </div>
              )}
        </CreateModal>
      )}
    </div>
  )
}
