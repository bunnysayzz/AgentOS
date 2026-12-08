/**
 * Domain API module for workspaces (T23 F1/F3): the one place the
 * workspace list is fetched, and the one place the selected workspace
 * name comes from.
 *
 * Before this module, six surfaces each ran their own
 * useQuery(keys.workspaces) with their own inline fetch (and the
 * Workspaces page fetched the same list a second way, through
 * GraphQL). Same key, but six copies of the fetch and six copies of
 * the guest-demo merge. Now there is one query hook (useWorkspaces),
 * one merged list (useWorkspaceList), and one derived selection
 * (useSelectedWorkspace). React Query dedupes on the one key, so the
 * list is fetched once no matter how many switchers render.
 */
import { useEffect, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useIsGuest } from '@/utils/guest'

/** One row of GET /workspaces/ (WorkspaceResponse). `is_personal` is
 * not a field the backend returns: the GraphQL twin mapped it to
 * false too, so the mapper does the same and the Workspaces page icon
 * behaves exactly as before. */
export interface WorkspaceListItem {
  id: string
  name: string
  slug: string
  description?: string | null
  is_personal: boolean
  role?: string | null
  created_at?: string
  is_demo?: boolean
  member_count?: number
}

/** The workspace list, REST. The one fetcher for the one key. */
export async function fetchWorkspaces(): Promise<WorkspaceListItem[]> {
  const { data } = await api.get('/workspaces/')
  const list: unknown[] = Array.isArray(data) ? data : []
  return list.map((row) => {
    const r = (row ?? {}) as Partial<WorkspaceListItem> & Record<string, unknown>
    return {
      id: String(r.id ?? ''),
      name: String(r.name ?? ''),
      slug: typeof r.slug === 'string' ? r.slug : '',
      description: (r.description as string | null) ?? null,
      is_personal: false,
      role: (r.role as string | null) ?? null,
      created_at: typeof r.created_at === 'string' ? r.created_at : undefined,
      is_demo: r.is_demo === true,
      member_count: typeof r.member_count === 'number' ? r.member_count : undefined,
    }
  })
}

export interface UseWorkspacesOptions {
  enabled?: boolean
  staleTime?: number
}

/**
 * The user's own workspaces, under the one key. Signed-in only:
 * guests have no workspace list (GET /workspaces is signed-in only),
 * so the query is skipped for them and they get the demo workspace
 * from useWorkspaceList instead. `enabled` is ANDed with that rule,
 * so lazy surfaces (CmdK) can still defer the fetch until opened.
 */
export function useWorkspaces(options: UseWorkspacesOptions = {}) {
  const isGuest = useIsGuest()
  return useQuery<WorkspaceListItem[]>({
    queryKey: keys.workspaces,
    queryFn: fetchWorkspaces,
    staleTime: options.staleTime,
    enabled: (options.enabled ?? true) && !isGuest,
  })
}

/**
 * The workspace list every switcher renders: the user's own
 * workspaces, plus the public demo workspace merged in for guests
 * only. A signed-in user never sees the demo here. The merge copies
 * the cached array first: pushing into the shared cache would make
 * the demo look like a membership to every reader.
 */
export function useWorkspaceList(options: UseWorkspacesOptions = {}): WorkspaceListItem[] {
  const isGuest = useIsGuest()
  const { data: workspaces } = useWorkspaces(options)
  const { data: demoWorkspace } = useDemoWorkspace(options.enabled ?? true)
  return useMemo(() => {
    const list: WorkspaceListItem[] = [...(Array.isArray(workspaces) ? workspaces : [])]
    if (isGuest && demoWorkspace?.id && !list.some((ws) => ws.id === demoWorkspace.id)) {
      list.push({
        id: demoWorkspace.id,
        name: demoWorkspace.name,
        slug: demoWorkspace.slug,
        description: demoWorkspace.description,
        is_personal: false,
        is_demo: true,
      })
    }
    return list
  }, [workspaces, isGuest, demoWorkspace])
}

/**
 * The selected workspace: the id comes from the store, the name is
 * derived from the list (F3). The store holds the id only, so a
 * rename can never leave a stale name in the sidebar: the name
 * follows the list cache, which renames invalidate. Null name while
 * the list is still loading.
 *
 * One exception: when the list is empty because its query failed
 * (backend 500, quota outage) or has not loaded yet, the name falls
 * back to the last-known name persisted in the store, so the sidebar
 * and header switchers keep showing the workspace instead of
 * vanishing. The live list name always wins when the list is there,
 * and every list load refreshes the stored fallback below.
 */
export function useSelectedWorkspace(): { id: string | null; name: string | null } {
  const selectedWorkspaceId = useWorkspaceStore((s) => s.selectedWorkspaceId)
  const storedName = useWorkspaceStore((s) => s.selectedWorkspaceName)
  const setStoredName = useWorkspaceStore((s) => s.setSelectedWorkspaceName)
  const list = useWorkspaceList()
  const liveName = selectedWorkspaceId
    ? (list.find((ws) => ws.id === selectedWorkspaceId)?.name ?? null)
    : null
  const name = liveName ?? storedName
  // Stash the live name as the fallback for the next outage. Guarded
  // on inequality so the store is not rewritten on every render.
  useEffect(() => {
    if (selectedWorkspaceId && liveName && liveName !== storedName) {
      setStoredName(liveName)
    }
  }, [selectedWorkspaceId, liveName, storedName, setStoredName])
  return { id: selectedWorkspaceId, name }
}
