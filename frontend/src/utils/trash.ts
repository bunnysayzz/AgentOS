import api from '@/services/api'
import { useToastStore } from '@/stores/toastStore'

export type TrashItemType = 'agent' | 'workflow' | 'prompt' | 'tool'

export interface TrashItem {
  id: string
  type: TrashItemType
  name: string
  deleted_at: string | null
  created_at: string | null
}

export async function restoreTrashItem(
  workspaceId: string,
  type: TrashItemType,
  id: string,
): Promise<void> {
  await api.post(`/workspaces/${workspaceId}/trash/${type}/${id}/restore`)
}

/** Undo toast after a soft delete. The delete already landed; Undo
 * calls the restore endpoint and then runs onRestored so the caller
 * can refetch its list. A failed restore says so and points at the
 * Trash page instead of pretending. */
export function deletedWithUndo(opts: {
  workspaceId: string
  type: TrashItemType
  id: string
  title: string
  message: string
  onRestored: () => void
}): void {
  useToastStore.getState().addToast({
    type: 'success',
    title: opts.title,
    message: opts.message,
    duration: 10000,
    action: {
      label: 'Undo',
      onClick: async () => {
        try {
          await restoreTrashItem(opts.workspaceId, opts.type, opts.id)
          opts.onRestored()
          useToastStore.getState().addToast({
            type: 'success',
            title: 'Restored',
            message: 'It is back where it was. Agents and workflows return as drafts.',
            duration: 4000,
          })
        } catch {
          useToastStore.getState().addToast({
            type: 'error',
            title: 'Could not restore',
            message: 'Open Trash from the sidebar and restore it there.',
            duration: 6000,
          })
        }
      },
    },
  })
}
