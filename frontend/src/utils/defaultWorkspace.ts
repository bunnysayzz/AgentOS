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
}

export function pickDefaultWorkspace<T extends DefaultWorkspaceCandidate>(
  list: T[] | null | undefined,
): T | null {
  if (!Array.isArray(list) || list.length === 0) return null
  return (
    list.find((w) => !w.is_demo && w.name !== 'Demo Workspace') ?? list[0]
  )
}
