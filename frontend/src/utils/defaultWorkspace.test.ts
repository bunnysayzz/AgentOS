import { describe, expect, it } from 'vitest'
import { pickDefaultWorkspace } from './defaultWorkspace'

describe('pickDefaultWorkspace', () => {
  it('picks the first non-demo workspace', () => {
    const list = [
      { id: 'demo', name: 'Demo Workspace', is_demo: true },
      { id: 'personal', name: 'Personal' },
      { id: 'other', name: 'Other' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('personal')
  })

  it('skips a user-seeded demo copy by name', () => {
    const list = [
      { id: 'copy', name: 'Demo Workspace' },
      { id: 'personal', name: 'Personal' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('personal')
  })

  it('picks the oldest non-demo workspace, not the first row of a list sorted by updated_at', () => {
    // Regression: the list arrives sorted by updated_at DESC, so the
    // first non-demo row was whichever workspace was touched last and
    // the landing workspace changed from one load to the next.
    const list = [
      { id: 'touched', name: 'Touched', created_at: '2026-12-06T00:00:00Z' },
      { id: 'personal', name: 'Personal', created_at: '2026-12-01T00:00:00Z' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('personal')
  })

  it('picks Personal over an older seeded workspace', () => {
    // Regression: an account whose only workspace was a seeded one
    // never got a Personal workspace and landed on the seed. Personal
    // is the default by rule, not by age.
    const list = [
      { id: 'seeded', name: 'Architecture Studio', created_at: '2026-08-01T00:00:00Z' },
      { id: 'personal', name: 'Personal', is_personal: true, created_at: '2026-12-15T00:00:00Z' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('personal')
  })

  it('picks a renamed Personal workspace by its flag', () => {
    const list = [
      { id: 'seeded', name: 'Architecture Studio', created_at: '2026-08-01T00:00:00Z' },
      { id: 'mine', name: 'My Stuff', is_personal: true, created_at: '2026-12-15T00:00:00Z' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('mine')
  })

  it('returns null when everything is a demo, never the demo', () => {
    // A signed-in user with no own workspace yet has no default here:
    // the demo is guest-only and is never a fallback. The caller lands
    // on Personal once the backend creates it on first access.
    const list = [{ id: 'copy', name: 'Demo Workspace' }]
    expect(pickDefaultWorkspace(list)).toBeNull()
    const publicDemo = [{ id: 'demo', name: 'Demo Workspace', is_demo: true }]
    expect(pickDefaultWorkspace(publicDemo)).toBeNull()
  })

  it('never defaults to someone else Personal where the user is a member', () => {
    const list = [
      { id: 'theirs', name: 'Personal', is_personal: true, role: 'member', created_at: '2026-01-01T00:00:00Z' },
      { id: 'mine', name: 'Personal', is_personal: true, role: 'owner', created_at: '2026-12-15T00:00:00Z' },
    ]
    expect(pickDefaultWorkspace(list)?.id).toBe('mine')
  })

  it('returns null for an empty or missing list', () => {
    expect(pickDefaultWorkspace([])).toBeNull()
    expect(pickDefaultWorkspace(null)).toBeNull()
    expect(pickDefaultWorkspace(undefined)).toBeNull()
  })
})
