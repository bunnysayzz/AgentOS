import { beforeEach, describe, expect, it, vi } from 'vitest'

// The interceptor handlers are exported from api.ts so they can be unit
// tested directly with plain config/error objects - no axios mocking or
// module-graph tricks required. The `api` instance is the axios instance
// created in api.ts (stubbed by the central mock in src/test/setup.ts).
import api, { TOKEN_REFRESH_TIMEOUT_MS, requestInterceptor, responseErrorInterceptor } from './api'
import axios from 'axios'
import { useAuthStore } from '@/stores/authStore'
import { getCurrentIdToken } from '@/services/firebase'

// Plain error stand-in - the interceptor only reads `response.status`,
// `config.url` and `config.headers`.
class MockAxiosError extends Error {
  config: any
  response: any
  constructor(message: string, _code?: string, config?: any) {
    super(message)
    this.config = config
  }
}

function make401Error(url: string) {
  const config = { url, headers: {}, _retry: false }
  const err: any = new MockAxiosError('Unauthorized', 'ERR_BAD_REQUEST', config)
  err.response = { status: 401, data: {} }
  err.config = config
  return err
}

describe('api client interceptors', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
    vi.clearAllMocks()
  })

  it('attaches the Bearer token when authenticated', () => {
    useAuthStore.getState().setAuth('access-123', 'refresh-123', null)
    const config = requestInterceptor({ headers: {} } as any)
    expect(config.headers.Authorization).toBe('Bearer access-123')
  })

  it('does not attach a token when logged out', () => {
    const config = requestInterceptor({ headers: {} } as any)
    expect(config.headers.Authorization).toBeUndefined()
  })

  it('refreshes a local JWT session on 401 and retries the original request', async () => {
    useAuthStore.getState().setAuth('old-access', 'refresh-abc', null)
    ;(axios.post as any).mockResolvedValueOnce({
      data: { access_token: 'new-access', refresh_token: 'new-refresh' },
    })
    ;(api as any).mockResolvedValue({ data: 'retried-ok' })

    const result = await responseErrorInterceptor(make401Error('/workspaces/'))

    expect(result).toEqual({ data: 'retried-ok' })
    expect(useAuthStore.getState().accessToken).toBe('new-access')
    expect(useAuthStore.getState().refreshToken).toBe('new-refresh')
    expect(axios.post).toHaveBeenCalledWith(
      expect.stringContaining('/auth/refresh'),
      { refresh_token: 'refresh-abc' },
    )
    // Local refresh won: the Firebase SDK was never asked
    expect(getCurrentIdToken).not.toHaveBeenCalled()
    const retriedConfig = (api as any).mock.calls[0][0]
    expect(retriedConfig.headers.Authorization).toBe('Bearer ' + 'new-access')
  })

  it('falls back to Firebase refresh when the local refresh token is dead', async () => {
    useAuthStore.getState().setAuth('old-access', 'dead-refresh', null)
    ;(axios.post as any).mockRejectedValueOnce(new Error('revoked'))
    ;(getCurrentIdToken as any).mockResolvedValueOnce('new-access')
    ;(api as any).mockResolvedValue({ data: 'retried-ok' })

    const result = await responseErrorInterceptor(make401Error('/workspaces/'))

    expect(result).toEqual({ data: 'retried-ok' })
    expect(useAuthStore.getState().accessToken).toBe('new-access')
    expect(getCurrentIdToken).toHaveBeenCalledWith(true)
  })

  it('refreshes the Firebase token on 401 and retries the original request', async () => {
    useAuthStore.getState().setAuth('old-access', 'refresh-123', null)
    ;(getCurrentIdToken as any).mockResolvedValueOnce('new-access')
    ;(api as any).mockResolvedValue({ data: 'retried-ok' })

    const result = await responseErrorInterceptor(make401Error('/workspaces/'))

    expect(result).toEqual({ data: 'retried-ok' })
    expect(useAuthStore.getState().accessToken).toBe('new-access')
    // The Firebase SDK was asked for a fresh ID token
    expect(getCurrentIdToken).toHaveBeenCalledWith(true)
    // The retried request carried the new token
    const retriedConfig = (api as any).mock.calls[0][0]
    expect(retriedConfig.headers.Authorization).toBe('Bearer new-access')
  })

  it('rejects and logs out when the refresh fails', async () => {
    useAuthStore.getState().setAuth('old-access', 'refresh-123', null)
    ;(getCurrentIdToken as any).mockResolvedValueOnce(null)

    // Stub location so jsdom doesn't throw on the navigation in debouncedLogout
    Object.defineProperty(window, 'location', {
      value: { replace: vi.fn(), href: 'http://localhost/' },
      configurable: true,
      writable: true,
    })

    await expect(responseErrorInterceptor(make401Error('/workspaces/'))).rejects.toBeDefined()

    // Debounced logout clears auth state
    await new Promise((r) => setTimeout(r, 150))
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
    expect(useAuthStore.getState().accessToken).toBeNull()
  })

  it('passes 401s straight through for guests (no logout/redirect)', async () => {
    // Guest browsing: no session token at all → the 401 must reject WITHOUT
    // clearing auth or navigating away (pages render guest/empty states).
    Object.defineProperty(window, 'location', {
      value: { replace: vi.fn(), href: 'http://localhost/' },
      configurable: true,
      writable: true,
    })

    await expect(responseErrorInterceptor(make401Error('/workspaces/'))).rejects.toBeDefined()

    // Give any (incorrectly scheduled) debounced logout time to run
    await new Promise((r) => setTimeout(r, 150))
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
    expect((window.location.replace as any).mock.calls.length).toBe(0)
    expect(getCurrentIdToken).not.toHaveBeenCalled()
  })

  it('passes non-401 errors straight through', async () => {
    const err: any = new MockAxiosError('Bad credentials', 'ERR_BAD_REQUEST', {
      url: '/auth/firebase',
      headers: {},
    })
    err.response = { status: 400, data: { detail: 'Invalid token' } }

    await expect(responseErrorInterceptor(err)).rejects.toEqual(err)
  })

  it('gives up instead of hanging when the Firebase token mint stalls', async () => {
    // Regression: a stalled getCurrentIdToken left the dashboard stats
    // query pending forever (skeleton, no error, no Retry), because the
    // refresh awaited the Firebase SDK with no timeout.
    vi.useFakeTimers()
    try {
      useAuthStore.getState().setAuth('old-access', '', null)
      ;(getCurrentIdToken as any).mockImplementationOnce(() => new Promise(() => {}))
      Object.defineProperty(window, 'location', {
        value: { replace: vi.fn(), href: 'http://localhost/' },
        configurable: true,
        writable: true,
      })

      const result = responseErrorInterceptor(make401Error('/workspaces/'))
      // Attach the assertion before advancing the timers: the rejection
      // fires while the timers advance, and a rejection with no handler
      // attached yet reads as an unhandled rejection.
      const assertion = expect(result).rejects.toBeDefined()
      await vi.advanceTimersByTimeAsync(TOKEN_REFRESH_TIMEOUT_MS + 200)
      await assertion
      expect(useAuthStore.getState().isAuthenticated).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('falls through to Firebase when the local refresh stalls', async () => {
    vi.useFakeTimers()
    try {
      useAuthStore.getState().setAuth('old-access', 'refresh-abc', null)
      ;(axios.post as any).mockImplementationOnce(() => new Promise(() => {}))
      ;(getCurrentIdToken as any).mockResolvedValueOnce('new-access')
      ;(api as any).mockResolvedValue({ data: 'retried-ok' })

      const result = responseErrorInterceptor(make401Error('/workspaces/'))
      const assertion = expect(result).resolves.toEqual({ data: 'retried-ok' })
      await vi.advanceTimersByTimeAsync(TOKEN_REFRESH_TIMEOUT_MS + 200)
      await assertion
      expect(useAuthStore.getState().accessToken).toBe('new-access')
    } finally {
      vi.useRealTimers()
    }
  })
})
