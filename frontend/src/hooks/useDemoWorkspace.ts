import { useQuery } from '@tanstack/react-query'
import { fetchDemoWorkspace, type DemoWorkspace } from '@/services/demo'

/** The public demo workspace, for guests and signed-in users alike.
 *
 * Guests have no workspace list, so this is their only workspace.
 * Signed-in users have their own workspaces, but the demo workspace is
 * still the one public, read-only workspace anyone can open — the
 * Workspaces page, both workspace switchers and CmdK all merge it in
 * from here. One cached query (key ['demo-workspace']) serves every
 * surface. When demo mode is off the endpoint 403s; retry is off so it
 * fails quiet and no demo entry renders.
 */
export function useDemoWorkspace(enabled = true) {
  return useQuery<DemoWorkspace>({
    queryKey: ['demo-workspace'],
    queryFn: fetchDemoWorkspace,
    staleTime: 5 * 60_000,
    retry: false,
    enabled,
  })
}
