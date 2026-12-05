/**
 * Pick the workspace a user should land on after sign-in, or when a
 * persisted selection turns out to be stale. The rule is one place so
 * Layout, Dashboard and WorkspaceDetail all heal the same way.
 *
 * A demo workspace is never the landing workspace for a signed-in user:
 * the public demo carries is_demo, and a user-seeded copy has no flag
 * but is always named "Demo Workspace" by the seeder. If every own
 * workspace is a demo (a brand-new user who only seeded the demo), fall
 * back to the first one rather than nothing.
 */
export interface DefaultWorkspaceCandidate {
  id: string
  name: string
  is_demo?: boolean
  created_at?: string
}

export function pickDefaultWorkspace<T extends DefaultWorkspaceCandidate>(
  list: T[] | null | undefined,
): T | null {
  if (!Array.isArray(list) || list.length === 0) return null
  // The default is the OLDEST own non-demo workspace, not the first row
  // of a list sorted by updated_at: that row changes whenever any
  // workspace is touched, so the landing workspace (and the dashboard
  // numbers) changed from one load to the next. Same rule as the
  // backend's workspace_service.pick_default_workspace, so both ends
  // heal to the same workspace. Without created_at, fall back to list
  // order.
  const own = list.filter((w) => !w.is_demo && w.name !== 'Demo Workspace')
  const pool = own.length > 0 ? own : list
  return pool.reduce((oldest, w) =>
    (w.created_at || '') < (oldest.created_at || '') ? w : oldest,
  )
}
