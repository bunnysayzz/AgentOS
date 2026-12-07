import { useQuery } from '@tanstack/react-query'
import { fetchDemoWorkspace, type DemoWorkspace } from '@/services/demo'
import { useIsGuest } from '@/utils/guest'
import { keys } from '@/api/keys'

/** The public demo workspace, for guests only.
 *
 * Guests have no workspace list, so this is their only workspace. A
 * signed-in user never sees the demo: not as default, not as
 * selected, not in any list. The query only fires for guests, so a
 * signed-in render never even fetches it. One cached query (key
 * keys.demoWorkspace) serves every surface. When demo mode is off the
 * endpoint 403s and the query fails quiet (see
 * shouldRetryDemoWorkspace) so no demo entry renders.
 */
/**
 * Retry a failed demo fetch once - but never when demo mode is off (403).
 *
 * The demo query feeds four surfaces (Workspaces page, both switchers,
 * CmdK) from one cached key, and it fires at app boot, when a cold dyno
 * can 503 or time out. With retry off, one transient blip silently
 * dropped the demo workspace from every surface for the whole session,
 * with no error shown anywhere. A 403 means the operator turned demo
 * mode off, so it still fails quiet by design.
 */
export function shouldRetryDemoWorkspace(failureCount: number, error: unknown): boolean {
  if (failureCount >= 1) return false
  const status = (error as { response?: { status?: number } })?.response?.status
  return status !== 403
}

export function useDemoWorkspace(enabled = true) {
  const isGuest = useIsGuest()
  return useQuery<DemoWorkspace>({
    queryKey: keys.demoWorkspace,
    queryFn: fetchDemoWorkspace,
    staleTime: 5 * 60_000,
    retry: shouldRetryDemoWorkspace,
    // Never fetch for a signed-in user: the demo is guest-only.
    enabled: enabled && isGuest,
  })
}
