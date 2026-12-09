import { beforeEach, describe, expect, it } from 'vitest'
import { useAuthStore, sessionExpired } from './authStore'

const USER = { id: 'u1', email: 'a@b.com', username: 'ab', fullName: 'A B' }

describe('authStore', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
  })

  it('starts unauthenticated', () => {
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
    expect(useAuthStore.getState().accessToken).toBeNull()
  })

  it('setAuth stores tokens and user', () => {
    useAuthStore.getState().setAuth('access', 'refresh', USER)
    const s = useAuthStore.getState()
    expect(s.accessToken).toBe('access')
    expect(s.refreshToken).toBe('refresh')
    expect(s.user).toEqual(USER)
    expect(s.isAuthenticated).toBe(true)
  })

  it('persists to localStorage', () => {
    useAuthStore.getState().setAuth('access', 'refresh', USER)
    const raw = localStorage.getItem('agentos-auth')
    expect(raw).toBeTruthy()
    expect(JSON.parse(raw!).state.accessToken).toBe('access')
  })

  it('clearAuth resets everything', () => {
    useAuthStore.getState().setAuth('a', 'r', USER)
    useAuthStore.getState().clearAuth()
    const s = useAuthStore.getState()
    expect(s.isAuthenticated).toBe(false)
    expect(s.accessToken).toBeNull()
    expect(s.refreshToken).toBeNull()
    expect(s.user).toBeNull()
  })

  it('setAuth records the sign-in time', () => {
    const before = Date.now()
    useAuthStore.getState().setAuth('access', 'refresh', USER)
    const s = useAuthStore.getState()
    expect(s.signedInAt).not.toBeNull()
    expect(s.signedInAt!).toBeGreaterThanOrEqual(before)
    expect(s.signedInAt!).toBeLessThanOrEqual(Date.now())
  })

  it('sessionExpired is false before the cap and true after it', () => {
    const now = Date.now()
    expect(sessionExpired(null, 24, now)).toBe(false)
    expect(sessionExpired(now - 23 * 3_600_000, 24, now)).toBe(false)
    expect(sessionExpired(now - 25 * 3_600_000, 24, now)).toBe(true)
    expect(sessionExpired(now - 25 * 3_600_000, 0, now)).toBe(false)
  })

  it('checkSessionTimeout signs out only past the cap', () => {
    useAuthStore.getState().setAuth('a', 'r', USER)
    useAuthStore.setState({ signedInAt: Date.now() - 23 * 3_600_000 })
    expect(useAuthStore.getState().checkSessionTimeout(24)).toBe(false)
    expect(useAuthStore.getState().isAuthenticated).toBe(true)

    useAuthStore.setState({ signedInAt: Date.now() - 25 * 3_600_000 })
    expect(useAuthStore.getState().checkSessionTimeout(24)).toBe(true)
    const s = useAuthStore.getState()
    expect(s.isAuthenticated).toBe(false)
    expect(s.signedInAt).toBeNull()
  })

  it('setUser updates the user without touching tokens', () => {
    useAuthStore.getState().setAuth('a', 'r', USER)
    useAuthStore.getState().setUser({ ...USER, fullName: 'New Name' })
    expect(useAuthStore.getState().user?.fullName).toBe('New Name')
    expect(useAuthStore.getState().accessToken).toBe('a')
  })

  it('setAccessToken refreshes the token without touching the user or sign-in time', () => {
    useAuthStore.getState().setAuth('a', 'r', USER)
    const signedInAt = useAuthStore.getState().signedInAt
    useAuthStore.getState().setAccessToken('fresh')
    const s = useAuthStore.getState()
    expect(s.accessToken).toBe('fresh')
    expect(s.refreshToken).toBe('r')
    expect(s.user).toEqual(USER)
    expect(s.isAuthenticated).toBe(true)
    expect(s.signedInAt).toBe(signedInAt)
  })
})
