import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import { useAuthStore } from '@/stores/authStore'
import { isLocalMode } from '@/utils/localMode'

/**
 * Which auth mode the persisted selection was set in. This is the
 * provenance the heal effects need: a demo selection stored while a
 * guest is not an explicit choice by a signed-in user, and the two must
 * not be confused. Without it, a returning signed-in user holding a
 * demo id from guest mode (or from before this field existed) was kept
 * on the demo workspace forever, because "selected === demo id" looked
 * like an explicit switch. A demo selection is only kept for a
 * signed-in user when its mode is 'signed-in'.
 */
export type WorkspaceSelectionMode = 'guest' | 'signed-in'

interface WorkspaceState {
  selectedWorkspaceId: string | null
  selectedWorkspaceName: string | null
  selectedWorkspaceMode: WorkspaceSelectionMode | null
  setSelectedWorkspace: (id: string, name: string, mode?: WorkspaceSelectionMode) => void
  clearSelectedWorkspace: () => void
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      selectedWorkspaceId: null,
      selectedWorkspaceName: null,
      selectedWorkspaceMode: null,
      setSelectedWorkspace: (id, name, mode) =>
        set({
          selectedWorkspaceId: id,
          selectedWorkspaceName: name,
          // An explicit mode wins; otherwise tag the selection with the
          // auth mode in force at the moment it was set, so every call
          // site gets the provenance right without passing it.
          selectedWorkspaceMode:
            mode ?? (useAuthStore.getState().isAuthenticated || isLocalMode() ? 'signed-in' : 'guest'),
        }),
      clearSelectedWorkspace: () =>
        set({ selectedWorkspaceId: null, selectedWorkspaceName: null, selectedWorkspaceMode: null }),
    }),
    {
      name: 'agentos-workspace',
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        selectedWorkspaceId: state.selectedWorkspaceId,
        selectedWorkspaceName: state.selectedWorkspaceName,
        selectedWorkspaceMode: state.selectedWorkspaceMode,
      }),
    },
  ),
)
