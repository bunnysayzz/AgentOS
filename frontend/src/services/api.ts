import axios, { AxiosError, InternalAxiosRequestConfig } from 'axios'
import { useAuthStore } from '@/stores/authStore'
import { firebaseAuth, firebaseSignOut, getCurrentIdToken } from '@/services/firebase'
import { isLocalMode } from '@/utils/localMode'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import type { NodeTypeEntry } from '@/types/canvas'

const API_BASE = getApiBaseUrl()


const api = axios.create({
  baseURL: API_BASE,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: 30_000,
})

// ─── Token refresh mutex (Firebase ID token) ──────────────────────────
let isRefreshing = false
let pendingRequests: Array<{
  resolve: (token: string) => void
  reject: (error: unknown) => void
}> = []

function processPendingRequests(token: string | null, error?: unknown) {
  pendingRequests.forEach(({ resolve, reject }) => {
    if (token) {
      resolve(token)
    } else {
      reject(error)
    }
  })
  pendingRequests = []
}

// ─── Bounded token refresh ──────────────────────────────────────────
// A token refresh that never answers must not stall the request that
// triggered it. The dashboard stats query caps GraphQL at 10s and the
// REST fallback at 10s, but a 401 used to hand the query to
// refreshSessionToken, which awaited the Firebase SDK (and the bare
// /auth/refresh POST) with no timeout at all: a stalled mint left the
// dashboard on its skeleton forever, with no error and no Retry. Cap
// the whole refresh at 10s; on timeout the caller falls through to
// logout or the error card instead of hanging. The timer is cleared
// on settle, so a fast refresh costs nothing.
export const TOKEN_REFRESH_TIMEOUT_MS = 10_000

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error('Token refresh timed out')), ms)
  })
  return Promise.race([promise, timeout]).finally(() => {
    clearTimeout(timer)
  })
}

// ─── Debounced logout to prevent multiple redirects ──────────────────
let logoutTimer: ReturnType<typeof setTimeout> | null = null

/**
 * Tell the server to revoke the current session (local JWT sign-ins).
 * Best effort: a failed call still clears the client session below.
 * Uses the bare axios instance so a 401 here never re-enters the
 * response interceptor. Firebase sign-ins have no server-side session
 * to revoke, so the call is a harmless no-op for them.
 */
export async function serverLogout(): Promise<void> {
  const token = useAuthStore.getState().accessToken
  if (!token || isLocalMode()) return
  try {
    await axios.post(
      `${API_BASE}/auth/logout`,
      {},
      { headers: { Authorization: `Bearer ${token}` }, timeout: TOKEN_REFRESH_TIMEOUT_MS },
    )
  } catch {
    /* ignore: client-side logout still happens */
  }
}

// ─── Shared session helpers (also used by the GraphQL client) ──────

/**
 * Session cleanup shared by the axios 401 flow and the GraphQL
 * UNAUTHENTICATED flow: revoke the server session (best effort),
 * sign out of Firebase, clear the store and the persisted auth key.
 * The caller decides where to land afterwards.
 */
export async function clearSession(): Promise<void> {
  await serverLogout()
  try { await firebaseSignOut(firebaseAuth) } catch { /* ignore */ }
  const { clearAuth } = useAuthStore.getState()
  clearAuth()
  // Only clear our own persisted auth key - never nuke other app data.
  localStorage.removeItem('agentos-auth')
}

/**
 * Log the user out and send them to the login page. The GraphQL
 * client uses this for UNAUTHENTICATED errors: same cleanup as the
 * axios 401 flow, but the destination is the login page with a
 * redirect back, since the caller is a signed-in page that cannot
 * render without a session.
 */
export async function logoutToLogin(redirect = '/dashboard'): Promise<void> {
  if (isLocalMode()) return
  await clearSession()
  window.location.replace(`/login?redirect=${redirect}`)
}

/**
 * Mint a fresh access token for the current session, the same way the
 * axios 401 interceptor does: local JWT sessions refresh through POST
 * /auth/refresh (server-side session, rotated); Firebase sign-ins
 * refresh through the Firebase SDK. Returns the new token, or null
 * when no refresh path worked. The GraphQL client reuses this so a
 * GraphQL UNAUTHENTICATED error gets the same one-retry treatment
 * as an axios 401.
 */
export async function refreshSessionToken(): Promise<string | null> {
  const currentState = useAuthStore.getState()
  // Local JWT session: try the server-side refresh first. A stored
  // refresh token means a local sign-in (Firebase sign-ins store an
  // empty refresh token). The bare axios instance is used so a 401
  // from /auth/refresh never re-enters the interceptor.
  if (currentState.refreshToken) {
    try {
      const resp = await withTimeout(
        axios.post(`${API_BASE}/auth/refresh`, {
          refresh_token: currentState.refreshToken,
        }),
        TOKEN_REFRESH_TIMEOUT_MS,
      )
      const data = resp?.data
      if (data?.access_token) {
        currentState.setAuth(
          data.access_token,
          data.refresh_token ?? '',
          currentState.user,
        )
        return data.access_token
      }
      throw new Error('Refresh returned no access token')
    } catch (localRefreshError) {
      // The refresh token is dead (logged out elsewhere, session
      // timed out, cap hit): fall through to the Firebase path,
      // which fails the same way and logs out.
      void localRefreshError
    }
  }

  // Force the Firebase SDK to mint a fresh ID token (it caches internally)
  const newToken = await withTimeout(getCurrentIdToken(true), TOKEN_REFRESH_TIMEOUT_MS)
  if (!newToken) {
    return null
  }
  currentState.setAuth(newToken, '', currentState.user)
  return newToken
}

function debouncedLogout() {
  // Local mode: there is no session to log out of - never clear auth or
  // navigate away. (The local user is constant; see stores/authStore.ts.)
  if (isLocalMode()) return

  if (logoutTimer) return // already scheduled
  logoutTimer = setTimeout(async () => {
    logoutTimer = null
    await clearSession()
    // Land on the dashboard in guest mode - no login wall.
    window.location.replace('/')
  }, 100)
}

// ─── Interceptor handlers (exported for direct unit testing) ─────────

/**
 * Attaches the current Firebase ID token to every outgoing request.
 * Exported so tests can invoke it without a live axios instance.
 */
export function requestInterceptor(config: InternalAxiosRequestConfig): InternalAxiosRequestConfig {
  // Local mode: the backend issues no token for the local user, so no
  // Bearer header is ever attached - requests go out as plain axios.
  if (isLocalMode()) return config

  const token = useAuthStore.getState().accessToken
  if (token && config.headers) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
}

/**
 * Handles 401 responses by refreshing the session token and retrying
 * queued requests. Local JWT sign-ins refresh through POST
 * /auth/refresh (server-side session, rotated); Firebase sign-ins
 * refresh through the Firebase SDK as before. Exported so tests can
 * invoke it with a plain error object.
 *
 * Guest mode: when there's no active session at all (visitor browsing the
 * app without signing in), 401s are passed through WITHOUT logging out or
 * redirecting - pages simply show empty/guest states.
 */
export async function responseErrorInterceptor(error: AxiosError) {
  const originalRequest = error.config as InternalAxiosRequestConfig & { _retry?: boolean }

  if (error.response?.status !== 401) {
    return Promise.reject(error)
  }

  // Local mode: no Firebase token exists to refresh and no session to log
  // out of - pass 401s straight through like the guest case below.
  if (isLocalMode()) {
    return Promise.reject(error)
  }

  // Guest browsing (no session token yet): don't force-logout/redirect, just
  // let the caller handle the 401 (pages render guest/empty states).
  const currentState = useAuthStore.getState()
  if (!currentState.accessToken) {
    return Promise.reject(error)
  }

  // If this request was already retried, give up
  if (originalRequest._retry) {
    debouncedLogout()
    return Promise.reject(error)
  }

  originalRequest._retry = true

  // If a refresh is already in progress, queue this request
  if (isRefreshing) {
    return new Promise<string>((resolve, reject) => {
      pendingRequests.push({ resolve, reject })
    }).then((newToken) => {
      if (originalRequest.headers) {
        originalRequest.headers.Authorization = `Bearer ${newToken}`
      }
      return api(originalRequest)
    })
  }

  isRefreshing = true

  try {
    const newToken = await refreshSessionToken()
    if (!newToken) {
      throw new Error('No active Firebase session')
    }

    // Retry all queued requests with the new token
    processPendingRequests(newToken)

    // Retry the original request
    if (originalRequest.headers) {
      originalRequest.headers.Authorization = `Bearer ${newToken}`
    }
    return api(originalRequest)
  } catch (refreshError) {
    // Refresh failed - reject all queued requests and logout
    processPendingRequests(null, refreshError)
    debouncedLogout()
    return Promise.reject(error)
  } finally {
    isRefreshing = false
  }
}

api.interceptors.request.use(requestInterceptor, (error) => Promise.reject(error))
api.interceptors.response.use((response) => response, responseErrorInterceptor)

// ─── API helpers ──────────────────────────────────────────
export const getApi = <T>(url: string, params?: Record<string, unknown>) =>
  api.get<T>(url, { params })

export const postApi = <T>(url: string, data?: unknown) =>
  api.post<T>(url, data)

export const putApi = <T>(url: string, data?: unknown) =>
  api.put<T>(url, data)

export const deleteApi = <T>(url: string) =>
  api.delete<T>(url)

/** Node type registry for the canvas palette (GET /workflows/node-types). */
export const getWorkflowNodeTypes = (wsId: string) =>
  api.get(`/workspaces/${wsId}/workflows/node-types`).then((r) => {
    // The palette must never render empty because the payload wore a
    // wrapper: accept the bare list and the common wrapped shapes,
    // and drop entries that are not node types at all.
    const data: unknown = r.data
    const list = Array.isArray(data)
      ? data
      : ((data as { node_types?: unknown; data?: unknown; items?: unknown })?.node_types ??
        (data as { data?: unknown })?.data ??
        (data as { items?: unknown })?.items)
    return (Array.isArray(list) ? list : []).filter(
      (t): t is NodeTypeEntry =>
        !!t && typeof t === 'object' && typeof (t as NodeTypeEntry).type === 'string',
    )
  })

export default api
