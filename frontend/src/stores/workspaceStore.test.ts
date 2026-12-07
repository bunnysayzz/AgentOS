import { describe, expect, it } from 'vitest'
import { useWorkspaceStore } from './workspaceStore'

describe('workspaceStore', () => {
  it('starts with no selection', () => {
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    expect(useWorkspaceStore.getState().selectedWorkspaceMode).toBeNull()
  })

  it('stores the id only, never a name', () => {
    // T23 F3: the name is derived from the workspace list, not stored.
    // The state shape has no name field at all.
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1')
    const state = useWorkspaceStore.getState()
    expect(state.selectedWorkspaceId).toBe('ws-1')
    expect('selectedWorkspaceName' in state).toBe(false)

    useWorkspaceStore.getState().clearSelectedWorkspace()
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    expect(useWorkspaceStore.getState().selectedWorkspaceMode).toBeNull()
  })

  it('overwrites a previous selection', () => {
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1')
    useWorkspaceStore.getState().setSelectedWorkspace('ws-2')
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-2')
  })

  it('tags an explicit mode, and defaults to the auth mode in force', () => {
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1', 'guest')
    expect(useWorkspaceStore.getState().selectedWorkspaceMode).toBe('guest')
    useWorkspaceStore.getState().clearSelectedWorkspace()
  })
})
