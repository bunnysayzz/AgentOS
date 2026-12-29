import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { Link } from 'react-router-dom'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { RefreshCwIcon, Trash2Icon } from '@/components/Icons'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'
import type { TrashItem } from '@/utils/trash'

const TYPE_LABEL: Record<TrashItem['type'], string> = {
  agent: 'Agent',
  workflow: 'Workflow',
  prompt: 'Prompt',
  tool: 'Tool',
}

export default function Trash() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Trash" description="Select a workspace to view its trash" wsId={wsId}>
      {(wsId) => <TrashContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function TrashContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const { canAdmin, role } = useWorkspaceRole(wsId)
  const isGuest = useIsGuest()

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.trash(wsId),
    queryFn: () =>
      api
        .get<{ items: TrashItem[]; retention: string }>(`/workspaces/${wsId}/trash`)
        .then((r) => r.data),
    enabled: canAdmin,
    retry: 1,
  })

  const invalidateLists = () => {
    qc.invalidateQueries({ queryKey: keys.trash(wsId) })
    qc.invalidateQueries({ queryKey: keys.agents(wsId) })
    qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
    qc.invalidateQueries({ queryKey: keys.prompts(wsId) })
    qc.invalidateQueries({ queryKey: keys.tools(wsId) })
    qc.invalidateQueries({ queryKey: keys.dashboardStats() })
  }

  // The row leaves at once (#499): invalidation alone kept a purged
  // or restored row enabled until the refetch landed, and forever
  // when that refetch failed. Roll back if the server refuses.
  const removeRow = (item: TrashItem) => {
    const previous = qc.getQueryData<{ items: TrashItem[]; retention: string }>(keys.trash(wsId))
    qc.setQueryData<{ items: TrashItem[]; retention: string }>(keys.trash(wsId), (old) =>
      old ? { ...old, items: old.items.filter((i) => !(i.type === item.type && i.id === item.id)) } : old,
    )
    return previous
  }

  const { mutate: restore, isPending: restoring } = useMutation({
    mutationFn: (item: TrashItem) =>
      api.post(`/workspaces/${wsId}/trash/${item.type}/${item.id}/restore`),
    onMutate: async (item) => {
      await qc.cancelQueries({ queryKey: keys.trash(wsId) })
      return { previous: removeRow(item) }
    },
    onSuccess: (_data, item) => {
      invalidateLists()
      toast.success(
        'Restored',
        item.type === 'tool'
          ? `"${item.name}" is back. Agent bindings were removed when it was deleted, so bind it again where needed.`
          : `"${item.name}" is back${item.type === 'prompt' ? '' : ' as a draft'}.`,
      )
    },
    onError: (err: unknown, _item, context) => {
      if (context?.previous) qc.setQueryData(keys.trash(wsId), context.previous)
      toast.error('Could not restore', apiErrorMessage(err))
    },
  })

  const { mutate: purge, isPending: purging } = useMutation({
    mutationFn: (item: TrashItem) =>
      api.delete(`/workspaces/${wsId}/trash/${item.type}/${item.id}`),
    onMutate: async (item) => {
      await qc.cancelQueries({ queryKey: keys.trash(wsId) })
      return { previous: removeRow(item) }
    },
    onSuccess: (_data, item) => {
      invalidateLists()
      toast.success('Permanently deleted', `"${item.name}" is gone for good.`)
    },
    onError: (err: unknown, _item, context) => {
      if (context?.previous) qc.setQueryData(keys.trash(wsId), context.previous)
      toast.error('Could not permanently delete', apiErrorMessage(err))
    },
  })

  const items = data?.items ?? []

  return (
    <div className="space-y-6">
      <PageHeader
        title="Trash"
        subtitle="Deleted agents, workflows, prompts and tools for this workspace"
        workspacePicker
      />

      {isGuest ? (
        <div className="glass-panel p-6 text-sm text-surface-300">
          Trash belongs to a workspace, so it needs an account.{' '}
          <Link to="/login?next=/trash" className="text-primary-400 hover:underline">Sign in</Link>{' '}
          to see it.
        </div>
      ) : !canAdmin && role !== null ? (
        <div className="glass-panel p-6 text-sm text-surface-300">
          Trash is admin only, same as deleting. Ask a workspace admin to
          restore or permanently delete an item.
        </div>
      ) : isLoading || !canAdmin ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : isError && items.length === 0 ? (
        <ListErrorCard title="Could not load trash" error={error} onRetry={refetch} />
      ) : (
        <>
          {isError && <StaleBadge onRetry={refetch} />}
          <p className="text-sm text-surface-400">
            {data?.retention ??
              'Items stay in trash until you restore them, permanently delete them, or delete the workspace or account. Nothing is auto-deleted.'}{' '}
            Restored agents and workflows come back as drafts, unpublished
            and switched off. Restored tools lose their old agent bindings.
          </p>
          {items.length === 0 ? (
            <EmptyState
              icon={<Trash2Icon size={24} />}
              title="Trash is empty"
              description="Deleted agents, workflows, prompts and tools land here first, so a delete is never final until you say so."
            />
          ) : (
            <div className="grid gap-3">
              {items.map((item) => (
                <div
                  key={`${item.type}-${item.id}`}
                  className="card flex flex-wrap items-center justify-between gap-3"
                >
                  <div className="min-w-0 flex-1">
                    <p className="font-medium text-surface-100 truncate">{item.name}</p>
                    <p className="text-sm text-surface-500">
                      {TYPE_LABEL[item.type]}
                      {item.deleted_at
                        ? ` · deleted ${new Date(item.deleted_at).toLocaleString()}`
                        : ''}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={restoring || purging}
                      onClick={() => restore(item)}
                      className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50"
                      aria-label={`Restore ${item.name}`}
                    >
                      <RefreshCwIcon size={14} /> Restore
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        confirm.danger(
                          'Permanently delete?',
                          `Permanently delete "${item.name}"? This cannot be undone and there is no copy left to restore.`,
                          async () => purge(item),
                          'Delete forever',
                        )
                      }
                      disabled={restoring || purging}
                      className="btn-danger disabled:opacity-50"
                      aria-label={`Permanently delete ${item.name}`}
                    >
                      Delete forever
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  )
}
