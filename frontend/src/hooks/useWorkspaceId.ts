import { useEffect } from 'react'
import { useParams } from 'react-router-dom'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useWorkspaces } from '@/api/workspaces'
import { pickDefaultWorkspace } from '@/utils/defaultWorkspace'

/**
 * The one way workspace-scoped pages resolve their workspace id: the
 * `:workspaceId` route param wins, otherwise the globally selected
 * workspace. Previously these three lines were copy-pasted into 15 pages.
 *
 * A stale selection heals here (#431): once the signed-in workspace
 * list is known and the selected id is not in it (deleted workspace,
 * a demo id carried over from a guest session, a duplicate Personal
 * from another account), pages get the default own workspace instead
 * of querying the phantom and rendering its zeros as truth. The
 * store is written back too, so the sidebar and every other surface
 * agree. While the list is loading, empty, or failed, the selection
 * passes through unchanged: there is nothing to heal against yet,
 * and Layout and Dashboard keep their own heal for those states.
 * Guests have no list (the query is skipped), so the demo id they
 * live in is never healed away. A route param is never rewritten:
 * a deep link names its workspace explicitly.
 */
export function useWorkspaceId(): string | null {
  const { workspaceId: paramWsId } = useParams<{ workspaceId?: string }>()
  const storeWsId = useWorkspaceStore((s) => s.selectedWorkspaceId)
  const setSelectedWorkspace = useWorkspaceStore((s) => s.setSelectedWorkspace)
  const { data: workspaces } = useWorkspaces()

  const list = Array.isArray(workspaces) ? workspaces : []
  const stale =
    !paramWsId &&
    !!storeWsId &&
    list.length > 0 &&
    !list.some((ws) => ws.id === storeWsId)
  const healed = stale ? pickDefaultWorkspace(list) : null

  useEffect(() => {
    if (healed) setSelectedWorkspace(healed.id, 'signed-in')
  }, [healed, setSelectedWorkspace])

  if (paramWsId) return paramWsId
  if (healed) return healed.id
  return storeWsId || null
}
