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
  selectedWorkspaceMode: WorkspaceSelectionMode | null
  setSelectedWorkspace: (id: string, mode?: WorkspaceSelectionMode) => void
  clearSelectedWorkspace: () => void
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      selectedWorkspaceId: null,
      selectedWorkspaceMode: null,
      // T23 F3: the store holds the id only. The name used to be stored
      // alongside it, so a rename left a stale name in the sidebar
      // until the next switch, and every writer had to pass a name it
      // had just read from somewhere else. The name is derived from
      // the workspace list now (useSelectedWorkspace in
      // api/workspaces.ts), which renames invalidate.
      setSelectedWorkspace: (id, mode) =>
        set({
          selectedWorkspaceId: id,
          // An explicit mode wins; otherwise tag the selection with the
          // auth mode in force at the moment it was set, so every call
          // site gets the provenance right without passing it.
          selectedWorkspaceMode:
            mode ?? (useAuthStore.getState().isAuthenticated || isLocalMode() ? 'signed-in' : 'guest'),
        }),
      clearSelectedWorkspace: () =>
        set({ selectedWorkspaceId: null, selectedWorkspaceMode: null }),
    }),
    {
      name: 'agentos-workspace',
      version: 2,
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        selectedWorkspaceId: state.selectedWorkspaceId,
        selectedWorkspaceMode: state.selectedWorkspaceMode,
      }),
      // v1 persisted a selectedWorkspaceName next to the id; v2 drops
      // it. A stored name from before the migration is ignored, never
      // read back into the store.
      migrate: (persisted, version) => {
        if (version < 2) {
          const old = (persisted ?? {}) as Record<string, unknown>
          delete old.selectedWorkspaceName
          return old as unknown as WorkspaceState
        }
        return persisted as WorkspaceState
      },
    },
  ),
)
