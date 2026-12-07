import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { useAuthStore } from '@/stores/authStore'
import { useIsGuest } from '@/utils/guest'
import { keys } from '@/api/keys'

const WRITER_ROLES = ['owner', 'admin', 'member']

/** The workspace role of the signed-in user, from GET /workspaces/:id.
 * Guests never fetch (the endpoint 401s for them). A signed-in user with
 * no membership here (e.g. a demo workspace viewer) has role null, so
 * they are read-only: the backend would 403 their writes. */
export function useWorkspaceRole(wsId: string | null) {
  const isGuest = useIsGuest()
  const isSuperuser = useAuthStore((s) => s.user?.isSuperuser)
  const { data } = useQuery({
    queryKey: keys.workspaceRole(wsId),
    queryFn: () => api.get<{ role?: string | null }>(`/workspaces/${wsId}`).then((r) => r.data),
    enabled: !!wsId && !isGuest,
    staleTime: 60_000,
  })
  const role = data?.role ?? null
  const canWrite = Boolean(isSuperuser) || WRITER_ROLES.includes(role || '')
  // Tool create/edit/delete need Admin (the tool API enforces it); a
  // member who sees those buttons would only get a 403.
  const canAdmin = Boolean(isSuperuser) || ['owner', 'admin'].includes(role || '')
  return { role, canWrite, canAdmin, isGuest }
}
