import { useAuthStore } from '@/stores/authStore'
import { isLocalMode } from '@/utils/localMode'

/** A guest is a visitor with no session on a deployment that has logins
 * (shared/demo/server mode). Local mode has no guests: the local user is
 * always signed in. */
export function useIsGuest(): boolean {
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  return !isAuthenticated && !isLocalMode()
}

/** Non-hook version for event handlers and services. */
export function isGuestNow(): boolean {
  return !useAuthStore.getState().isAuthenticated && !isLocalMode()
}

export const GUEST_BANNER_TEXT =
  'Guest demo - read-only, data resets hourly. Sign up / Log in to save your work'
