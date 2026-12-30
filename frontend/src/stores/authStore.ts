import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import { isLocalMode, LOCAL_USER } from '@/utils/localMode'

interface AuthUser {
  id: string
  email: string
  username: string
  fullName: string
  avatarUrl?: string
  isSuperuser?: boolean
  isVerified?: boolean
}

interface AuthState {
  accessToken: string | null
  refreshToken: string | null
  user: AuthUser | null
  isAuthenticated: boolean
  /**
   * Ephemeral (never persisted): true right after a fresh sign-in so the
   * dashboard can show a one-time welcome. Cleared on sign-out, on page
   * refresh (persist does not store it), and once the welcome is shown
   * (acknowledgeWelcome).
   */
  justSignedIn: boolean
  /** When the current sign-in started (ms since epoch, persisted). The
   * session_timeout_hours deployment setting caps the sign-in at N hours
   * from this timestamp; Firebase tokens still refresh hourly underneath,
   * this is the app-level session cap. Null when signed out. */
  signedInAt: number | null
  setAuth: (access: string, refresh: string, user: AuthUser | null) => void
  clearAuth: () => void
  /**
   * Replace just the stored access token, leaving the user, the sign-in
   * time and the session cap alone. The Firebase auth-state sync uses it
   * to refresh a persisted (possibly expired) ID token from the live
   * Firebase session after a reload, without resetting the session.
   */
  setAccessToken: (access: string) => void
  setUser: (user: AuthUser | null) => void
  acknowledgeWelcome: () => void
  /** Sign out when the session is older than timeoutHours. Returns true
   * when it signed out, false otherwise. No-op in local mode. */
  checkSessionTimeout: (timeoutHours: number) => boolean
}

/** Pure check used by checkSessionTimeout and its tests. */
export function sessionExpired(signedInAt: number | null, timeoutHours: number, now = Date.now()): boolean {
  if (signedInAt === null || !(timeoutHours > 0)) return false
  return now - signedInAt > timeoutHours * 3_600_000
}

// Local mode (VITE_LOCAL_MODE=1): the backend serves a synthetic local
// user and no token, so the store starts authenticated as that user and
// stays that way - setAuth/clearAuth are no-ops below and the persisted
// merge ignores any stored session. Shared mode starts logged out, as
// before.
const LOCAL_AUTH_STATE = {
  accessToken: null,
  refreshToken: null,
  user: { ...LOCAL_USER },
  isAuthenticated: true,
  justSignedIn: false,
  signedInAt: null,
}

const INITIAL_STATE = isLocalMode()
  ? LOCAL_AUTH_STATE
  : {
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
      justSignedIn: false,
      signedInAt: null,
    }

export const useAuthStore = create<AuthState>()(
  persist(
    (set, get) => ({
      ...INITIAL_STATE,

      setAuth: (access, refresh, user) => {
        // No real sign-in exists in local mode: the local user is constant.
        if (isLocalMode()) return
        set({
          accessToken: access,
          refreshToken: refresh,
          user,
          isAuthenticated: true,
          justSignedIn: true,
          signedInAt: Date.now(),
        })
      },

      clearAuth: () => {
        // Nothing to sign out of in local mode: the local user is constant.
        if (isLocalMode()) return
        set({
          accessToken: null,
          refreshToken: null,
          user: null,
          isAuthenticated: false,
          justSignedIn: false,
          signedInAt: null,
        })
      },

      setUser: (user) => set({ user }),

      setAccessToken: (access) => {
        // No real token exists in local mode: the local user is constant.
        if (isLocalMode()) return
        set({ accessToken: access })
      },

      acknowledgeWelcome: () => set({ justSignedIn: false }),

      checkSessionTimeout: (timeoutHours) => {
        if (isLocalMode()) return false
        const state = get()
        if (!state.isAuthenticated) return false
        if (!sessionExpired(state.signedInAt, timeoutHours)) return false
        get().clearAuth()
        return true
      },
    }),
    {
      name: 'agentos-auth',
      storage: createJSONStorage(() => localStorage),

      // justSignedIn is deliberately NOT persisted: a page refresh must
      // clear it so "Welcome back" only ever shows once, right after login.
      partialize: (state) => ({
        accessToken: state.accessToken,
        refreshToken: state.refreshToken,
        user: state.user,
        isAuthenticated: state.isAuthenticated,
        signedInAt: state.signedInAt,
      }),

      merge: (persisted, current) => {
        // Local mode: the store is the constant local user - never let a
        // stored session overwrite it.
        if (isLocalMode()) return current

        const persistedState = persisted as Partial<AuthState> | undefined
        if (!persistedState) return current

        // A previous local-mode run may have persisted the synthetic local
        // user; it is not a real shared-mode session, so ignore it.
        if (persistedState.user?.id === LOCAL_USER.id) return current

        if (current.isAuthenticated && current.accessToken) {
          return current
        }

        return {
          ...current,
          accessToken: persistedState.accessToken ?? current.accessToken,
          refreshToken: persistedState.refreshToken ?? current.refreshToken,
          user: persistedState.user ?? current.user,
          isAuthenticated: persistedState.isAuthenticated ?? current.isAuthenticated,
          signedInAt: persistedState.signedInAt ?? current.signedInAt,
        }
      },
    },
  ),
)
