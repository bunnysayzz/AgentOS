import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ChevronRightIcon, CopyIcon, PlusIcon, Trash2Icon, WorkflowIcon } from '@/components/Icons'
import api from '@/services/api'
import { fetchWorkflows } from '@/services/graphql'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import ItemIcon from '@/components/ItemIcon'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { apiErrorMessage } from '@/types/api'
import type { WF } from '@/pages/WorkflowDetail'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { CRON_PRESETS } from '@/components/cronPresets'

const DEFAULT_FORM = { name: '', description: '', trigger_type: 'manual', schedule_cron: '' }
import { useIsGuest } from '@/utils/guest'
import { keys } from '@/api/keys'
import { deletedWithUndo } from '@/utils/trash'

export default function Workflows() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Workflows" description="Select a workspace to view workflows" wsId={wsId}>
      {(wsId) => <WorkflowsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function WorkflowsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { workspaceId: paramWsId } = useParams<{ workspaceId?: string }>()
  const [showCreate, setShowCreate] = useState(false)
  const isGuest = useIsGuest()
  const { canWrite, canAdmin } = useWorkspaceRole(wsId)
  const [searchParams, setSearchParams] = useSearchParams()
  // ?new=1 (dashboard CTA) opens the create form directly.
  useEffect(() => {
    if (searchParams.get('new') === '1') {
      setShowCreate(true)
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Entry point only - run once on mount.
  }, [])

  const [form, setForm] = useState(DEFAULT_FORM)
  const [search, setSearch] = useState('')

  const { data: workflows, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.workflows(wsId),
    queryFn: () => fetchWorkflows({ workspaceId: wsId }),
    enabled: !!wsId,
  })

  const detailPath = (id: string) => paramWsId ? `/workspaces/${paramWsId}/workflows/${id}` : `/workflows/${id}`

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post<WF>(`/workspaces/${wsId}/workflows/`, { ...d }).then((r) => r.data),
    onSuccess: (data) => {
      // The new row lands in the list cache at once, not when the
      // refetch happens to land: same pattern as the workspace create
      // (#218). The invalidate below still refetches so the server
      // stays the source of truth.
      if (data?.id) {
        qc.setQueryData<WF[]>(keys.workflows(wsId), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((w) => w.id === data.id) ? list : [...list, data]
        })
      }
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setShowCreate(false)
      setForm(DEFAULT_FORM)
      // Continue the story: land on the new workflow's canvas, which
      // offers the templates for an empty workflow (C8).
      navigate(detailPath(data.id))
      toast.success('Workflow created', `"${data.name}" is ready.`)
    },
    onError: (err: unknown) => toast.error('Could not create workflow', apiErrorMessage(err)),
  })

  const list: WF[] = Array.isArray(workflows) ? workflows : []
  const visible = search.trim()
    ? list.filter((w) => `${w.name} ${w.description ?? ''} ${w.trigger_type ?? ''}`.toLowerCase().includes(search.trim().toLowerCase()))
    : list

  // Duplicate (#472): copy lands draft, manual trigger, no schedule.
  const { mutate: duplicateWorkflow } = useMutation({
    mutationFn: (id: string) => api.post<WF>(`/workspaces/${wsId}/workflows/${id}/duplicate`).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('Workflow duplicated', `"${data?.name ?? 'Copy'}" is a draft with a manual trigger. Arm it when ready.`)
      if (data?.id) navigate(detailPath(data.id))
    },
    onError: (err: unknown) => toast.error('Could not duplicate workflow', apiErrorMessage(err)),
  })

  // ── Delete a whole workflow ──
  // The backend endpoint existed all along; the list just never
  // called it, so a workflow could only lose nodes one at a time,
  // never itself. Admin only (the API enforces it).
  const { mutate: deleteWorkflow } = useMutation({
    mutationFn: (id: string) => api.delete(`/workspaces/${wsId}/workflows/${id}`),
    onSuccess: (_data, id) => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      deletedWithUndo({
        workspaceId: wsId, type: 'workflow', id,
        title: 'Workflow moved to trash',
        message: 'Restore it from Trash any time. It comes back as a draft.',
        onRestored: () => {
          qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
          qc.invalidateQueries({ queryKey: keys.trash(wsId) })
        },
      })
    },
    onError: (err: unknown) => toast.error('Could not delete workflow', apiErrorMessage(err)),
  })

  return (
    <div className="space-y-6">
      <PageHeader
        title="Workflows"
        subtitle={isError ? undefined : isLoading ? 'Loading workflows…' : `${list.length} workflow${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={isGuest ? (<Link to="/login?next=/workflows&reason=Creating+workflows+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating workflows needs an account"><PlusIcon size={16} />Sign in to create</Link>) : canWrite ? (<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Workflow</button>) : undefined}
      />
      {isError && list.length > 0 && <StaleBadge onRetry={refetch} />}
      {list.length > 3 && (
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search workflows by name, description or trigger"
          aria-label="Search workflows"
          className="input w-full max-w-md"
        />
      )}
      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : isError && list.length === 0 ? (
        <ListErrorCard title="Could not load workflows" error={error} onRetry={refetch} />
      ) : list.length === 0 ? (
        <EmptyState
          icon={<WorkflowIcon size={24} />}
          title="No workflows yet"
          description="Create your first workflow to automate AI agent tasks"
          action={isGuest ? (<Link to="/login?next=/workflows&reason=Creating+workflows+needs+an+account" className="btn-primary">Create Workflow</Link>) : canWrite ? (<button onClick={() => setShowCreate(true)} className="btn-primary">Create Workflow</button>) : undefined}
        />
      ) : (
        visible.length === 0 ? (
        <p className="text-sm text-surface-500">No workflows match "{search}".</p>
      ) : (
        <div className="grid gap-3">
          {visible.map((wf) => (
            <div key={wf.id} onClick={() => navigate(detailPath(wf.id))} className="card flex items-center justify-between group cursor-pointer hover:border-surface-600/50 transition-all duration-200">
              <div className="flex items-center gap-4">
                <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/20 to-primary-600/20 border border-primary-500/10 flex items-center justify-center">
                  <ItemIcon kind="workflow" name={wf.name} category={wf.trigger_type} description={wf.description} size={18} className="text-primary-400" />
                </div>
                <div>
                  <p className="font-medium group-hover:text-primary-400 transition-colors">{wf.name}</p>
                  <p className="text-sm text-surface-500">{wf.trigger_type || 'manual'} · {wf.status} · {wf.created_at?.slice(0, 10)}</p>
                </div>
              </div>
              <div className="flex items-center gap-1">
                {canWrite && !isGuest && (
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); duplicateWorkflow(wf.id) }}
                    className="p-2 rounded-lg text-surface-500 hover:text-primary-400 hover:bg-surface-800 transition-all"
                    title="Duplicate workflow (draft copy, no schedule)"
                    aria-label={`Duplicate ${wf.name}`}
                  >
                    <CopyIcon size={15} />
                  </button>
                )}
                {canAdmin && (
                  <button
                    type="button"
                    onClick={(e) => { e.stopPropagation(); confirm.danger('Delete workflow?', `Delete "${wf.name}"? It moves to Trash and can be restored there as a draft.`, async () => deleteWorkflow(wf.id), 'Delete workflow') }}
                    className="p-2 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                    title="Delete workflow"
                    aria-label={`Delete ${wf.name}`}
                  >
                    <Trash2Icon size={15} />
                  </button>
                )}
                <ChevronRightIcon size={16} className="text-surface-500 opacity-0 group-hover:opacity-100 transition-opacity" />
              </div>
            </div>
          ))}
        </div>
      ))}
      {showCreate && !isGuest && canWrite && (
        <CreateModal
          title="Create Workflow"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary">Cancel</button>
              <button onClick={() => create(form)} disabled={!form.name.trim() || creating} className="btn-primary flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Create</>}
              </button>
            </>
          }
        >
          <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="My Workflow" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" /></div>
          <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label><textarea placeholder="What does this workflow do?" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} className="input-field min-h-[60px] resize-none" rows={2} /></div>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Trigger</label>
            <select value={form.trigger_type} onChange={(e) => setForm({ ...form, trigger_type: e.target.value })} className="input-field">
              <option value="manual">Manual | run from this page</option>
              <option value="webhook">Webhook | fire via HTTP POST</option>
              <option value="schedule">Schedule | run on a cron</option>
              <option value="form">Form | run from a public form</option>
            </select>
          </div>
          {form.trigger_type === 'schedule' && (
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Schedule</label>
              <div className="flex flex-wrap gap-2 mb-2">
                {CRON_PRESETS.map((p) => (
                  <button
                    key={p.cron}
                    type="button"
                    onClick={() => setForm({ ...form, schedule_cron: p.cron })}
                    className="chip hover:bg-surface-700"
                  >
                    {p.label}
                  </button>
                ))}
              </div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">Custom cron (advanced)</label>
              <input type="text" placeholder="0 8 * * *" value={form.schedule_cron} onChange={(e) => setForm({ ...form, schedule_cron: e.target.value })} className="input-field font-mono" />
              <p className="text-xs text-surface-500 mt-1">5 fields: minute hour day-of-month month day-of-week (UTC)</p>
            </div>
          )}
          <p className="text-xs text-surface-500">After creating, the canvas opens — start from a template or drag nodes from the palette.</p>
        </CreateModal>
      )}
    </div>
  )
}
