import type { ReactNode } from 'react'
import WorkspaceRequired from '@/components/WorkspaceRequired'
import { useWorkspaceListState } from '@/api/workspaces'

interface RequireWorkspaceProps {
  /** Workspace id from useWorkspaceId(); null renders the fallback. */
  wsId: string | null
  title: string
  description?: string
  /** Render-prop so the guarded content receives a non-null id. */
  children: (wsId: string) => ReactNode
}

/**
 * The single workspace guard for every workspace-scoped page. Pages render:
 *
 *   export default function Tools() {
 *     const wsId = useWorkspaceId()
 *     return (
 *       <RequireWorkspace title="Tools" description="…" wsId={wsId}>
 *         {(wsId) => <ToolsContent wsId={wsId} />}
 *       </RequireWorkspace>
 *     )
 *   }
 *
 * …instead of copy-pasting `if (!wsId) return <WorkspaceRequired …/>`
 * (which itself embeds the WorkspaceSelector fallback) into each page.
 */
export default function RequireWorkspace({ wsId, title, description, children }: RequireWorkspaceProps) {
  const { isLoading: listLoading } = useWorkspaceListState()
  // No selection yet and the list is still in flight: the workspace is
  // usually about to be healed to the default (Layout), so show a
  // loading card, not the "Select a workspace" gate. The gate used to
  // flash up on every fresh sign-in while the list was loading.
  if (!wsId && listLoading) return <WorkspaceRequired title={title} loading />
  if (!wsId) return <WorkspaceRequired title={title} description={description} />
  return <>{children(wsId)}</>
}
