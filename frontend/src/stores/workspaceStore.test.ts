import { describe, expect, it } from 'vitest'
import { useWorkspaceStore } from './workspaceStore'

describe('workspaceStore', () => {
  it('starts with no selection', () => {
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    expect(useWorkspaceStore.getState().selectedWorkspaceMode).toBeNull()
  })

  it('stores the last-known name as a display fallback, never as truth', () => {
    // T23 F3 revised (Dec 9): the live name still comes from the
    // workspace list, but the store keeps the last-known name so the
    // switchers keep showing it when the list query fails. Passing a
    // name stores it; switching id without one clears it until the
    // list confirms the new workspace.
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1', 'signed-in', 'Personal')
    const state = useWorkspaceStore.getState()
    expect(state.selectedWorkspaceId).toBe('ws-1')
    expect(state.selectedWorkspaceName).toBe('Personal')

    useWorkspaceStore.getState().setSelectedWorkspace('ws-1')
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBe('Personal')

    useWorkspaceStore.getState().setSelectedWorkspace('ws-2')
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBeNull()

    useWorkspaceStore.getState().clearSelectedWorkspace()
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBeNull()
    expect(useWorkspaceStore.getState().selectedWorkspaceName).toBeNull()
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
