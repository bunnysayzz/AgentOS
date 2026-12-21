import { useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { clearPersistedQueryCache } from '@/query/client'

/**
 * Guest mode and signed-in mode are independent: each loads only its own
 * data, and nothing is carried across the boundary. The selected
 * workspace is persisted in localStorage and the query cache holds
 * workspace-scoped responses, so on any auth flip (sign-in, sign-out
 * from the sidebar, a session timing out, Firebase dropping the session,
 * sign-out in another tab) drop both. Layout then re-derives the default
 * for the new mode: the demo workspace for guests, the user's own
 * workspace when signed in. Without this, a guest kept the signed-in
 * user's "Personal" selection (and its cached data) after the session
 * expired, and a signed-in user kept the guest's demo selection after
 * logging in.
 */
export default function AuthModeReset() {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const queryClient = useQueryClient()
  const prevRef = useRef(isAuthenticated)
  useEffect(() => {
    if (prevRef.current === isAuthenticated) return
    prevRef.current = isAuthenticated
    useWorkspaceStore.getState().clearSelectedWorkspace()
    queryClient.clear()
    clearPersistedQueryCache()
  }, [isAuthenticated, queryClient])
  return null
}
