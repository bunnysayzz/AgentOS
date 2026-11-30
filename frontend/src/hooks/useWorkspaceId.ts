import { useParams } from 'react-router-dom'
import { useWorkspaceStore } from '@/stores/workspaceStore'

/**
 * The one way workspace-scoped pages resolve their workspace id: the
 * `:workspaceId` route param wins, otherwise the globally selected
 * workspace. Previously these three lines were copy-pasted into 15 pages.
 */
export function useWorkspaceId(): string | null {
  const { workspaceId: paramWsId } = useParams<{ workspaceId?: string }>()
  const storeWsId = useWorkspaceStore((s) => s.selectedWorkspaceId)
  return paramWsId || storeWsId || null
}
