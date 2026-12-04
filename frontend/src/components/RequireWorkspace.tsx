import type { ReactNode } from 'react'
import WorkspaceRequired from '@/components/WorkspaceRequired'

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
  if (!wsId) return <WorkspaceRequired title={title} description={description} />
  return <>{children(wsId)}</>
}
