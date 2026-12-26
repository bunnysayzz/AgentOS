import { useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { useAuthStore } from '@/stores/authStore'
import { useIsGuest } from '@/utils/guest'
import { keys } from '@/api/keys'
import type { WorkspaceListItem } from '@/api/workspaces'

const WRITER_ROLES = ['owner', 'admin', 'member']

/** The workspace role of the signed-in user, from GET /workspaces/:id.
 * Guests never fetch (the endpoint 401s for them). A signed-in user with
 * no membership here (e.g. a demo workspace viewer) has role null, so
 * they are read-only: the backend would 403 their writes.
 *
 * ``isLoading`` is true only while the role is still unknown (#458):
 * surfaces must not flash "needs a member role" at an owner whose
 * role fetch has not landed yet. The cached workspace list already
 * carries each row's role, so seed from it when present and the
 * answer is known on first paint. */
export function useWorkspaceRole(wsId: string | null) {
  const isGuest = useIsGuest()
  const isSuperuser = useAuthStore((s) => s.user?.isSuperuser)
  // Cache read only: never fetches on its own, just seeds from the
  // list the switcher already loaded. A subscribing disabled query
  // here disturbed fake-timer race tests elsewhere, so read the
  // cache directly instead.
  const qc = useQueryClient()
  const cachedWorkspaces = qc.getQueryData<WorkspaceListItem[]>(keys.workspaces)
  const cachedRole = wsId
    ? cachedWorkspaces?.find((ws) => ws.id === wsId)?.role ?? null
    : null
  const { data, isLoading: fetchLoading, isError } = useQuery({
    queryKey: keys.workspaceRole(wsId),
    queryFn: () => api.get<{ role?: string | null }>(`/workspaces/${wsId}`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
    staleTime: 60_000,
  })
  const role = data?.role ?? cachedRole
  const isLoading = Boolean(
    wsId && !isGuest && !isSuperuser && data === undefined
    && cachedRole === null && fetchLoading && !isError,
  )
  const canWrite = Boolean(isSuperuser) || WRITER_ROLES.includes(role || '')
  // Tool create/edit/delete need Admin (the tool API enforces it); a
  // member who sees those buttons would only get a 403.
  const canAdmin = Boolean(isSuperuser) || ['owner', 'admin'].includes(role || '')
  return { role, canWrite, canAdmin, isGuest, isLoading }
}
