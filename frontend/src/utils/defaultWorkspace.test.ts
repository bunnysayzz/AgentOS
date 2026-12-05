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

  it('falls back to the first workspace when everything is a demo', () => {
    const list = [{ id: 'copy', name: 'Demo Workspace' }]
    expect(pickDefaultWorkspace(list)?.id).toBe('copy')
  })

  it('returns null for an empty or missing list', () => {
    expect(pickDefaultWorkspace([])).toBeNull()
    expect(pickDefaultWorkspace(null)).toBeNull()
    expect(pickDefaultWorkspace(undefined)).toBeNull()
  })
})
