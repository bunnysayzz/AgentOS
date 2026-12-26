import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useIsGuest } from '@/utils/guest'
import RequireWorkspace from '@/components/RequireWorkspace'
import PageHeader from '@/components/PageHeader'
import MembersPanel from '@/components/MembersPanel'

/** Sidebar Members page: who has access to the selected workspace,
 * their roles, remove/revoke, transfer and leave. Same panel as the
 * workspace page, so the controls cannot drift. Switch workspace in
 * the sidebar to manage another one. */
export default function Members() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Members" description="Select a workspace to manage its members" wsId={wsId}>
      {(id) => <MembersContent wsId={id} />}
    </RequireWorkspace>
  )
}

function MembersContent({ wsId }: { wsId: string }) {
  const isGuest = useIsGuest()
  const { data: workspace, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: keys.workspace(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
  })

  if (isGuest) {
    return (
      <div className="max-w-3xl mx-auto space-y-6">
        <PageHeader title="Members" subtitle="Sign in to see who has access to your workspace." />
      </div>
    )
  }

  const myRole = workspace?.role || 'guest'

  return (
    <div className="max-w-3xl mx-auto space-y-6">
      <PageHeader
        title="Members"
        subtitle={
          workspace?.name
            ? `People with access to ${workspace.name}. Switch workspace in the sidebar to manage another one.`
            : 'People with access to this workspace.'
        }
      />
      {isLoading ? (
        <div className="glass-panel p-5 animate-pulse">
          <div className="h-5 w-40 bg-surface-800 rounded" />
        </div>
      ) : isError ? (
        // A failed load (quota 429 included) is not proof of
        // non-membership (#462): say the load failed and offer retry.
        <div className="glass-panel p-5 space-y-3" role="alert">
          <p className="text-sm text-surface-300">
            Could not load this workspace, so your membership could not be checked.
            {error instanceof Error && error.message ? ` ${error.message}` : ''}
          </p>
          <button type="button" className="btn-primary text-xs" disabled={isFetching}
            onClick={() => void refetch()}>
            {isFetching ? 'Retrying...' : 'Retry'}
          </button>
        </div>
      ) : myRole === 'guest' ? (
        <div className="glass-panel p-5">
          <p className="text-sm text-surface-500">
            You are not a member of this workspace, so there is no member list to show.
          </p>
        </div>
      ) : (
        <MembersPanel
          workspaceId={wsId}
          workspaceName={workspace?.name || 'this workspace'}
          isPersonal={!!workspace?.is_personal}
          myRole={myRole}
        />
      )}
    </div>
  )
}
