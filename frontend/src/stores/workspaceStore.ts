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
  /** Last-known name of the selected workspace, persisted. The live
   * name still comes from the workspace list (useSelectedWorkspace);
   * this is only the fallback that keeps the switcher showing
   * "Personal" when the list query fails or is still loading, instead
   * of the whole switcher vanishing. A rename updates it as soon as
   * the list loads again. */
  selectedWorkspaceName: string | null
  selectedWorkspaceMode: WorkspaceSelectionMode | null
  setSelectedWorkspace: (id: string, mode?: WorkspaceSelectionMode, name?: string | null) => void
  setSelectedWorkspaceName: (name: string | null) => void
  clearSelectedWorkspace: () => void
}

export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set, get) => ({
      selectedWorkspaceId: null,
      selectedWorkspaceName: null,
      selectedWorkspaceMode: null,
      // T23 F3, revised: the store holds the id only as the source of
      // truth, and the name is derived from the workspace list whenever
      // the list is available. But the name used to be stored nowhere,
      // so a failed list query (backend 500, quota outage) left the
      // switchers with no name at all and they rendered nothing: the
      // workspace switcher and its initial tile vanished from the
      // sidebar and the header. The persisted last-known name below is
      // a display fallback only, never the source of truth: the list
      // name wins whenever the list loads, and switching to a different
      // id without a name clears it until the list confirms the new one.
      setSelectedWorkspace: (id, mode, name) =>
        set({
          selectedWorkspaceId: id,
          selectedWorkspaceName:
            name !== undefined
              ? name
              : id === get().selectedWorkspaceId
                ? get().selectedWorkspaceName
                : null,
          // An explicit mode wins; otherwise tag the selection with the
          // auth mode in force at the moment it was set, so every call
          // site gets the provenance right without passing it.
          selectedWorkspaceMode:
            mode ?? (useAuthStore.getState().isAuthenticated || isLocalMode() ? 'signed-in' : 'guest'),
        }),
      setSelectedWorkspaceName: (name) =>
        set({ selectedWorkspaceName: name }),
      clearSelectedWorkspace: () =>
        set({ selectedWorkspaceId: null, selectedWorkspaceName: null, selectedWorkspaceMode: null }),
    }),
    {
      name: 'agentos-workspace',
      version: 2,
      storage: createJSONStorage(() => localStorage),
      partialize: (state) => ({
        selectedWorkspaceId: state.selectedWorkspaceId,
        selectedWorkspaceName: state.selectedWorkspaceName,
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
