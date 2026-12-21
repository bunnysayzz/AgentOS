/**
 * Pick the workspace a user should land on after sign-in, or when a
 * persisted selection turns out to be stale. The rule is one place so
 * Layout, Dashboard and WorkspaceDetail all heal the same way.
 *
 * A demo workspace is never the landing workspace for a signed-in user:
 * the public demo carries is_demo, and a user-seeded copy has no flag
 * but is always named "Demo Workspace" by the seeder. If the list has
 * no own workspace yet, there is no default here: the caller lands on
 * Personal once the backend creates it on first access. The demo is
 * guest-only and is never a fallback.
 */
export interface DefaultWorkspaceCandidate {
  id: string
  name: string
  is_demo?: boolean
  is_personal?: boolean
  role?: string | null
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
  if (own.length === 0) return null
  // Personal always wins, even when an older seeded or team workspace
  // exists: the signed-in default is Personal by rule, not by age.
  const personal = own.filter((w) => (w.is_personal || w.name === 'Personal') && (w.role == null || w.role === 'owner'))
  if (personal.length > 0) {
    return personal.reduce((oldest, w) =>
      (w.created_at || '') < (oldest.created_at || '') ? w : oldest,
    )
  }
  return own.reduce((oldest, w) =>
    (w.created_at || '') < (oldest.created_at || '') ? w : oldest,
  )
}
