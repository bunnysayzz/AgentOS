import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// setup.ts mocks '@/services/firebase' for other test files - re-enable the
// REAL module here so we exercise the actual sign-in fallback logic.
vi.unmock('@/services/firebase')

// Guarantee the module sees Firebase as configured regardless of whether a
// local .env file is present (CI runs without secrets).
vi.hoisted(() => {
  for (const key of [
    'VITE_FIREBASE_API_KEY',
    'VITE_FIREBASE_AUTH_DOMAIN',
    'VITE_FIREBASE_PROJECT_ID',
    'VITE_FIREBASE_STORAGE_BUCKET',
    'VITE_FIREBASE_MESSAGING_SENDER_ID',
    'VITE_FIREBASE_APP_ID',
  ]) {
    vi.stubEnv(key, 'test-value')
  }
})

const mocks = vi.hoisted(() => {
  const signInWithPopup = vi.fn()
  const signInWithRedirect = vi.fn()
  const getRedirectResult = vi.fn()
  const onAuthStateChanged = vi.fn()
  const signInWithEmailAndPassword = vi.fn()
  const createUserWithEmailAndPassword = vi.fn()
  const sendEmailVerification = vi.fn()
  const sendPasswordResetEmail = vi.fn()
  const signOut = vi.fn()
  const reauthenticateWithCredential = vi.fn()
  const updatePassword = vi.fn()
  const setPersistence = vi.fn().mockResolvedValue(undefined)
  class EmailAuthProvider {
    static credential() {
      return {}
    }
  }
  class GoogleAuthProvider {
    setCustomParameters() {
      return this
    }
  }
  // The module captures `auth = getAuth(app)` once at import; exposing the
  // SAME currentUser object lets tests flip emailVerified / sign-out state.
  const currentUser = {
    uid: 'u1',
    email: 'a@b.com',
    emailVerified: false,
    getIdToken: vi.fn().mockResolvedValue('token-1'),
    reload: vi.fn(function (this: any) {
      this.emailVerified = true
      return Promise.resolve()
    }),
  }
  const getAuth = vi.fn(() => ({ currentUser }))
  const getApps = vi.fn(() => [])
  const getApp = vi.fn(() => ({}))
  const initializeApp = vi.fn(() => ({}))
  const getStorage = vi.fn()
  const ref = vi.fn()
  const uploadBytes = vi.fn()
  const getDownloadURL = vi.fn()
  return {
    signInWithPopup,
    signInWithRedirect,
    getRedirectResult,
    onAuthStateChanged,
    signInWithEmailAndPassword,
    createUserWithEmailAndPassword,
    sendEmailVerification,
    sendPasswordResetEmail,
    signOut,
    reauthenticateWithCredential,
    updatePassword,
    setPersistence,
    EmailAuthProvider,
    GoogleAuthProvider,
    getAuth,
    getApps,
    getApp,
    initializeApp,
    getStorage,
    ref,
    uploadBytes,
    getDownloadURL,
    currentUser,
  }
})

vi.mock('firebase/auth', () => ({
  getAuth: mocks.getAuth,
  GoogleAuthProvider: mocks.GoogleAuthProvider,
  signInWithPopup: mocks.signInWithPopup,
  signInWithRedirect: mocks.signInWithRedirect,
  getRedirectResult: mocks.getRedirectResult,
  onAuthStateChanged: mocks.onAuthStateChanged,
  signInWithEmailAndPassword: mocks.signInWithEmailAndPassword,
  createUserWithEmailAndPassword: mocks.createUserWithEmailAndPassword,
  sendEmailVerification: mocks.sendEmailVerification,
  sendPasswordResetEmail: mocks.sendPasswordResetEmail,
  signOut: mocks.signOut,
  reauthenticateWithCredential: mocks.reauthenticateWithCredential,
  updatePassword: mocks.updatePassword,
  setPersistence: mocks.setPersistence,
  browserLocalPersistence: 'local',
  EmailAuthProvider: mocks.EmailAuthProvider,
}))

vi.mock('firebase/app', () => ({
  initializeApp: mocks.initializeApp,
  getApps: mocks.getApps,
  getApp: mocks.getApp,
}))

vi.mock('firebase/storage', () => ({
  getStorage: mocks.getStorage,
  ref: mocks.ref,
  uploadBytes: mocks.uploadBytes,
  getDownloadURL: mocks.getDownloadURL,
}))

import {
  loginWithGoogle,
  attachAuthStateSync,
  checkGoogleRedirect,
  getCurrentIdToken,
  sendPasswordResetEmailWrapper,
  resendVerificationEmail,
  reloadFirebaseUser,
  firebaseHasPasswordProvider,
  firebaseAuth,
} from '@/services/firebase'
import { useAuthStore } from '@/stores/authStore'

describe('loginWithGoogle', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('returns { user, idToken } when the popup completes inline', async () => {
    const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-123') }
    mocks.signInWithPopup.mockResolvedValue({ user })

    const result = await loginWithGoogle()

    expect(result).toEqual({ user, idToken: 'token-123' })
    expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('agentos_google_redirect')).toBeNull()
  })

  it('falls back to the same-tab redirect when the popup throws the benign hidden-tab storage error', async () => {
    // Desktop Safari fullscreen: the popup hides the opener tab, and the
    // Firebase SDK's IndexedDB layer throws this message-only error (no code)
    // during sign-in. loginWithGoogle must NOT surface it - it must start the
    // redirect flow instead.
    mocks.signInWithPopup.mockRejectedValue(new Error('Database is closing/hidden'))

    const result = await loginWithGoogle()

    expect(result).toBeNull()
    expect(mocks.signInWithRedirect).toHaveBeenCalledTimes(1)
    expect(sessionStorage.getItem('agentos_google_redirect')).toBe('1')
  })

  it('falls back to the same-tab redirect when the popup is blocked', async () => {
    mocks.signInWithPopup.mockRejectedValue({ code: 'auth/popup-blocked', message: 'Popup blocked' })

    const result = await loginWithGoogle()

    expect(result).toBeNull()
    expect(mocks.signInWithRedirect).toHaveBeenCalledTimes(1)
  })

  it('retries the popup once after auth/internal-error and succeeds on the warmed-up attempt', async () => {
    // Safari fullscreen: the first popup handshake can fail with the generic
    // auth/internal-error, but the attempt warms the auth iframe and the
    // retry very often completes inline. loginWithGoogle must retry before
    // ever falling back to the slower redirect flow.
    const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-123') }
    mocks.signInWithPopup
      .mockRejectedValueOnce({ code: 'auth/internal-error', message: 'Firebase: Error (auth/internal-error).' })
      .mockResolvedValueOnce({ user })

    const result = await loginWithGoogle()

    expect(result).toEqual({ user, idToken: 'token-123' })
    expect(mocks.signInWithPopup).toHaveBeenCalledTimes(2)
    expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('agentos_google_redirect')).toBeNull()
  })

  it('falls back to the same-tab redirect when auth/internal-error persists across the retry', async () => {
    // Desktop Safari fullscreen: the popup opens in a NEW window and the
    // popup↔iframe postMessage handshake fails, which the Firebase SDK wraps
    // as the generic auth/internal-error. loginWithGoogle must NOT surface it
    // as an error banner - it must start the same-tab redirect flow, which
    // completes the identical sign-in.
    mocks.signInWithPopup.mockRejectedValue({
      code: 'auth/internal-error',
      message: 'Firebase: Error (auth/internal-error).',
    })

    const result = await loginWithGoogle()

    expect(result).toBeNull()
    expect(mocks.signInWithRedirect).toHaveBeenCalledTimes(1)
    expect(sessionStorage.getItem('agentos_google_redirect')).toBe('1')
  })

  it('attempts the popup first on Safari (it works in normal windows), falling back to redirect only on failure', async () => {
    // Safari is popup-first: the popup completes in normal windows/tabs (the
    // user's own evidence), so going redirect-only would throw away the
    // working path. Fullscreen-window failures surface as auth/internal-error
    // and are handled by the retry + redirect fallback in other tests.
    const originalUA = navigator.userAgent
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15',
      configurable: true,
    })
    try {
      const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-123') }
      mocks.signInWithPopup.mockResolvedValue({ user })

      const result = await loginWithGoogle()

      expect(result).toEqual({ user, idToken: 'token-123' })
      expect(mocks.signInWithPopup).toHaveBeenCalledTimes(1)
      expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
    } finally {
      Object.defineProperty(navigator, 'userAgent', { value: originalUA, configurable: true })
    }
  })

  it('uses the redirect flow for iOS in-app browsers (WKWebView)', async () => {
    // In-app browsers (Instagram/Facebook/DuckDuckGo) wrap WKWebView, which
    // has no reliable popup support - straight to the same-tab redirect.
    const originalUA = navigator.userAgent
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148',
      configurable: true,
    })
    try {
      const result = await loginWithGoogle()

      expect(result).toBeNull()
      expect(mocks.signInWithPopup).not.toHaveBeenCalled()
      expect(mocks.signInWithRedirect).toHaveBeenCalledTimes(1)
    } finally {
      Object.defineProperty(navigator, 'userAgent', { value: originalUA, configurable: true })
    }
  })

  it('on real Safari NEVER starts the ITP-broken redirect when the popup fails - throws an actionable message', async () => {
    // Safari fullscreen: the popup opens in a separate window and the SDK
    // wraps the broken handshake as auth/internal-error. Safari's ITP then
    // swallows the redirect return (auth domain ≠ app origin), so the old
    // redirect fallback stranded users with a poisoned pending-redirect
    // state. Real Safari must show a clear message instead.
    const originalUA = navigator.userAgent
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15',
      configurable: true,
    })
    try {
      mocks.signInWithPopup.mockRejectedValue({
        code: 'auth/internal-error',
        message: 'Firebase: Error (auth/internal-error).',
      })

      await expect(loginWithGoogle()).rejects.toThrow(/blocked by Safari/)
      expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
      expect(sessionStorage.getItem('agentos_google_redirect')).toBeNull()
    } finally {
      Object.defineProperty(navigator, 'userAgent', { value: originalUA, configurable: true })
    }
  })

  it('on real Safari the hidden-tab storage error also surfaces the actionable message, never the redirect', async () => {
    const originalUA = navigator.userAgent
    Object.defineProperty(navigator, 'userAgent', {
      value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1',
      configurable: true,
    })
    try {
      mocks.signInWithPopup.mockRejectedValue(new Error('Database is closing/hidden'))

      await expect(loginWithGoogle()).rejects.toThrow(/blocked by Safari/)
      expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
    } finally {
      Object.defineProperty(navigator, 'userAgent', { value: originalUA, configurable: true })
    }
  })

  it('self-heals a stale pending redirect: consumes it and returns the waiting user', async () => {
    // A previous redirect return never completed (Safari ITP), leaving the
    // SDK's pending-redirect state. The next popup attempt throws
    // auth/redirect-operation-pending - loginWithGoogle must consume the
    // stale state; if a valid result IS waiting, the sign-in already
    // completed and we return it inline (no re-prompting the user).
    const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-123') }
    mocks.signInWithPopup.mockRejectedValueOnce({
      code: 'auth/redirect-operation-pending',
      message: 'A redirect is already in progress',
    })
    mocks.getRedirectResult.mockResolvedValue({ user })

    const result = await loginWithGoogle()

    expect(result).toEqual({ user, idToken: 'token-123' })
    expect(mocks.getRedirectResult).toHaveBeenCalledTimes(1)
    expect(mocks.signInWithPopup).toHaveBeenCalledTimes(1)
    expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
  })

  it('self-heals a stale pending redirect: clears it and retries the popup once', async () => {
    // No valid result waiting - getRedirectResult clears the stale state and
    // returns null. The popup was never really attempted, so retry it once.
    const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-123') }
    mocks.signInWithPopup
      .mockRejectedValueOnce({ code: 'auth/redirect-operation-pending', message: 'pending' })
      .mockResolvedValueOnce({ user })
    mocks.getRedirectResult.mockResolvedValue(null)

    const result = await loginWithGoogle()

    expect(result).toEqual({ user, idToken: 'token-123' })
    expect(mocks.getRedirectResult).toHaveBeenCalledTimes(1)
    expect(mocks.signInWithPopup).toHaveBeenCalledTimes(2)
    expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
  })

  it('self-heals a stale pending redirect that blocks the redirect fallback start', async () => {
    // The popup is blocked AND the redirect fallback start is blocked by the
    // same stale pending state - consume it, then retry the redirect once.
    mocks.signInWithPopup.mockRejectedValue({ code: 'auth/popup-blocked', message: 'blocked' })
    mocks.signInWithRedirect
      .mockRejectedValueOnce({ code: 'auth/redirect-operation-pending', message: 'pending' })
      .mockResolvedValueOnce(undefined)
    mocks.getRedirectResult.mockResolvedValue(null)

    const result = await loginWithGoogle()

    expect(result).toBeNull()
    expect(mocks.getRedirectResult).toHaveBeenCalledTimes(1)
    expect(mocks.signInWithRedirect).toHaveBeenCalledTimes(2)
  })

  it('rethrows the original benign error if starting the redirect also fails', async () => {
    // The popup throws the hidden-tab error AND the redirect fallback fails
    // (e.g. the browser is still mid-flight with the just-opened popup). The
    // benign root cause must win so the UI shows the form again instead of a
    // confusing redirect banner.
    mocks.signInWithPopup.mockRejectedValue(new Error('Database is closing/hidden'))
    mocks.signInWithRedirect.mockRejectedValue({ code: 'auth/cancelled-popup-request', message: 'Popup cancelled' })

    await expect(loginWithGoogle()).rejects.toThrow('Database is closing/hidden')
  })

  it('rethrows real user-facing errors (e.g. wrong account credential)', async () => {
    const realError = { code: 'auth/account-exists-with-different-credential', message: 'This account already exists.' }
    mocks.signInWithPopup.mockRejectedValue(realError)

    await expect(loginWithGoogle()).rejects.toBe(realError)
    expect(mocks.signInWithRedirect).not.toHaveBeenCalled()
  })
})

describe('checkGoogleRedirect', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
    // Default: no signed-in session, so the timeout paths below exercise
    // the failure branch. Tests that need a live session set it back.
    ;(firebaseAuth as { currentUser: unknown }).currentUser = null
  })

  it('shows the form immediately on a normal page load (no redirect flag, no pending result)', async () => {
    // A plain visit to /login (not a redirect return) must show the form
    // right away - and the always-on getRedirectResult call also clears any
    // stale pending-redirect state in the SDK as a side effect.
    mocks.getRedirectResult.mockResolvedValue(null)
    mocks.onAuthStateChanged.mockImplementation(() => () => {})
    const onSuccess = vi.fn()
    const onNoRedirect = vi.fn()

    const cleanup = checkGoogleRedirect(onSuccess, onNoRedirect)

    await vi.waitFor(() => expect(onNoRedirect).toHaveBeenCalledTimes(1))
    expect(onSuccess).not.toHaveBeenCalled()
    cleanup()
  })

  it('completes an orphaned redirect result even without our flag (page reloaded before it landed)', async () => {
    // If the page reloaded between the redirect return and result processing,
    // our custom flag is gone but the SDK result may still be pending.
    const user = { uid: 'u1', getIdToken: vi.fn().mockResolvedValue('token-orphan') }
    mocks.getRedirectResult.mockResolvedValue({ user })
    mocks.onAuthStateChanged.mockImplementation(() => () => {})
    const onSuccess = vi.fn()
    const onNoRedirect = vi.fn()

    const cleanup = checkGoogleRedirect(onSuccess, onNoRedirect)

    await vi.waitFor(() => expect(onSuccess).toHaveBeenCalledWith(user, 'token-orphan'))
    expect(onNoRedirect).not.toHaveBeenCalled()
    cleanup()
  })

  it('fires onTimeout (not just onNoRedirect) when a redirect return never completes', async () => {
    // Safari ITP swallowing the cross-origin result: the page restores the
    // form AND explains what happened via onTimeout.
    vi.useFakeTimers()
    try {
      sessionStorage.setItem('agentos_google_redirect', '1')
      mocks.getRedirectResult.mockResolvedValue(null)
      mocks.onAuthStateChanged.mockImplementation(() => () => {})
      const onNoRedirect = vi.fn()
      const onTimeout = vi.fn()

      const cleanup = checkGoogleRedirect(vi.fn(), onNoRedirect, onTimeout)
      await vi.advanceTimersByTimeAsync(8000)

      expect(onTimeout).toHaveBeenCalledTimes(1)
      expect(onNoRedirect).not.toHaveBeenCalled()
      cleanup()
    } finally {
      vi.useRealTimers()
    }
  })

  it('on timeout, completes the sign-in when the session actually finished (bug 14)', async () => {
    // Popup opened as a separate tab: getRedirectResult returns null and
    // onAuthStateChanged never fires, but the session landed in storage.
    // The timeout must consult the real auth state before declaring
    // failure - a completed sign-in finishes instead of showing the
    // false "didn't complete" error.
    vi.useFakeTimers()
    try {
      sessionStorage.setItem('agentos_google_redirect', '1')
      mocks.getRedirectResult.mockResolvedValue(null)
      mocks.onAuthStateChanged.mockImplementation(() => () => {})
      // The session landed in storage even though the redirect result
      // never arrived: the SDK holds the signed-in user.
      ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
      mocks.currentUser.getIdToken.mockResolvedValueOnce('token-late')
      const onSuccess = vi.fn()
      const onNoRedirect = vi.fn()
      const onTimeout = vi.fn()

      const cleanup = checkGoogleRedirect(onSuccess, onNoRedirect, onTimeout)
      await vi.advanceTimersByTimeAsync(8000)

      expect(onSuccess).toHaveBeenCalledWith(mocks.currentUser, 'token-late')
      expect(onTimeout).not.toHaveBeenCalled()
      expect(onNoRedirect).not.toHaveBeenCalled()
      cleanup()
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the form after a bounded wait when the redirect result never lands', async () => {
    // Safari ITP can swallow the redirect result: getRedirectResult returns
    // null and onAuthStateChanged never fires. The page must not leave the
    // user staring at the spinner - onNoRedirect (shows the form) fires
    // within a bounded time (8s), while the listener stays alive for late
    // results.
    vi.useFakeTimers()
    try {
      sessionStorage.setItem('agentos_google_redirect', '1')
      mocks.getRedirectResult.mockResolvedValue(null)
      mocks.onAuthStateChanged.mockImplementation(() => () => {})
      const onSuccess = vi.fn()
      const onNoRedirect = vi.fn()

      const cleanup = checkGoogleRedirect(onSuccess, onNoRedirect)
      await vi.advanceTimersByTimeAsync(8000)

      expect(onNoRedirect).toHaveBeenCalledTimes(1)
      expect(onSuccess).not.toHaveBeenCalled()
      cleanup()
    } finally {
      vi.useRealTimers()
    }
  })

  it('shows the form after a bounded wait on a plain load when getRedirectResult hangs', async () => {
    // Plain /login visit, no redirect flag: if getRedirectResult never
    // settles (slow/blocked IndexedDB), the page sat on the "Signing you
    // in…" spinner with no way forward - the 8s guard used to be armed
    // only for redirect returns. It now restores the form silently: the
    // user never attempted Google sign-in, so no error banner.
    vi.useFakeTimers()
    try {
      mocks.getRedirectResult.mockReturnValue(new Promise(() => {}))
      mocks.onAuthStateChanged.mockImplementation(() => () => {})
      const onSuccess = vi.fn()
      const onNoRedirect = vi.fn()
      const onTimeout = vi.fn()

      const cleanup = checkGoogleRedirect(onSuccess, onNoRedirect, onTimeout)
      await vi.advanceTimersByTimeAsync(8000)

      expect(onNoRedirect).toHaveBeenCalledTimes(1)
      expect(onSuccess).not.toHaveBeenCalled()
      expect(onTimeout).not.toHaveBeenCalled()
      cleanup()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('attachAuthStateSync', () => {
  function fireAuthState(user: unknown) {
    const calls = mocks.onAuthStateChanged.mock.calls
    const callback = calls[calls.length - 1]?.[1]
    expect(callback).toBeDefined()
    callback(user)
  }

  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
    vi.clearAllMocks()
  })

  it('hydrates the store when Firebase reports a signed-in user and the store is empty', async () => {
    const user = {
      uid: 'uid-1',
      email: 'a@b.com',
      displayName: 'A B',
      photoURL: 'https://x/p.png',
      getIdToken: vi.fn().mockResolvedValue('fresh-token'),
    }

    const unsub = attachAuthStateSync()
    expect(unsub).not.toBeNull()

    fireAuthState(user)

    await vi.waitFor(() => expect(useAuthStore.getState().accessToken).toBe('fresh-token'))
    expect(useAuthStore.getState().isAuthenticated).toBe(true)
    expect(useAuthStore.getState().user?.email).toBe('a@b.com')
    expect(useAuthStore.getState().user?.fullName).toBe('A B')
    unsub?.()
  })

  it('refreshes the token but does not clobber an existing session with the coarser Firebase profile', async () => {
    useAuthStore.setState({
      accessToken: 'existing-token',
      refreshToken: '',
      user: { id: 'u1', email: 'kept@b.com', username: 'kept', fullName: 'Kept User' },
      isAuthenticated: true,
    })

    attachAuthStateSync()
    fireAuthState({
      uid: 'uid-1',
      email: 'other@b.com',
      displayName: 'Other',
      photoURL: null,
      getIdToken: vi.fn().mockResolvedValue('fresh-token'),
    })

    // The live Firebase session refreshes the persisted token (the stored
    // one may have expired while the tab was closed), but the stored
    // backend profile stays authoritative.
    await vi.waitFor(() => expect(useAuthStore.getState().accessToken).toBe('fresh-token'))
    expect(useAuthStore.getState().user?.email).toBe('kept@b.com')
  })

  it('clears the store when Firebase reports no session but the store is authenticated (cross-tab logout)', async () => {
    // Fake timers: the clear waits out the 5s grace period, which is as
    // long as the default test timeout, so advance time instead of
    // waiting for it in real time.
    vi.useFakeTimers()
    try {
      useAuthStore.setState({
        accessToken: 'stale-token',
        refreshToken: '',
        user: { id: 'u1', email: 'x@b.com', username: 'x', fullName: 'X' },
        isAuthenticated: true,
      })
      localStorage.setItem('agentos-auth', JSON.stringify({ state: {} }))
      // The recheck at clear time reads the SDK's currentUser: a real
      // sign-out has it null, so set the shared mock the same way.
      ;(firebaseAuth as { currentUser: unknown }).currentUser = null

      attachAuthStateSync()
      fireAuthState(null)

      // Still signed in inside the grace period.
      expect(useAuthStore.getState().accessToken).toBe('stale-token')
      await vi.advanceTimersByTimeAsync(5000)

      // The clear runs after the grace period (a slow Firebase restore
      // must not delete the session, but a real sign-out still syncs).
      expect(useAuthStore.getState().accessToken).toBeNull()
      expect(useAuthStore.getState().isAuthenticated).toBe(false)
      expect(localStorage.getItem('agentos-auth')).toBeNull()
    } finally {
      vi.useRealTimers()
      // Put the shared mock user back for the tests after this one.
      ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
    }
  })

  it('does not clear when the session arrives inside the grace period (slow restore)', async () => {
    // A slow IndexedDB restore: the SDK fires null first, then the user
    // a moment later. The old 1250ms grace deleted the session before
    // the restore landed; the user event must cancel the pending clear.
    useAuthStore.setState({
      accessToken: 'stale-token',
      refreshToken: '',
      user: { id: 'u1', email: 'x@b.com', username: 'x', fullName: 'X' },
      isAuthenticated: true,
    })

    attachAuthStateSync()
    fireAuthState(null)
    fireAuthState({
      uid: 'uid-1',
      email: 'x@b.com',
      displayName: 'X',
      photoURL: null,
      getIdToken: vi.fn().mockResolvedValue('fresh-token'),
    })

    await vi.waitFor(() => expect(useAuthStore.getState().accessToken).toBe('fresh-token'))
    expect(useAuthStore.getState().isAuthenticated).toBe(true)
    expect(localStorage.getItem('agentos-auth')).not.toBeNull()
  })

  it('leaves guests untouched when Firebase reports no session and the store is empty', async () => {
    attachAuthStateSync()
    fireAuthState(null)

    expect(useAuthStore.getState().accessToken).toBeNull()
    expect(useAuthStore.getState().isAuthenticated).toBe(false)
  })
})

describe('getCurrentIdToken', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
  })

  afterEach(() => {
    ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
  })

  it('returns the current user token without waiting when a user is signed in', async () => {
    const user = { getIdToken: vi.fn().mockResolvedValue('live-token') }
    ;(firebaseAuth as { currentUser: unknown }).currentUser = user

    await expect(getCurrentIdToken(true)).resolves.toBe('live-token')
    expect(user.getIdToken).toHaveBeenCalledWith(true)
    expect(mocks.onAuthStateChanged).not.toHaveBeenCalled()
  })

  it('waits for the session to restore instead of returning null at boot', async () => {
    // A 401 refresh that runs before the SDK restores the persisted
    // session used to see currentUser null and log the user out.
    ;(firebaseAuth as { currentUser: unknown }).currentUser = null
    const user = { getIdToken: vi.fn().mockResolvedValue('restored-token') }
    mocks.onAuthStateChanged.mockImplementation((_auth: unknown, cb: (u: unknown) => void) => {
      setTimeout(() => cb(user), 10)
      return () => {}
    })

    await expect(getCurrentIdToken()).resolves.toBe('restored-token')
    expect(user.getIdToken).toHaveBeenCalledWith(false)
  })

  it('returns null when no session arrives within the wait', async () => {
    vi.useFakeTimers()
    try {
      ;(firebaseAuth as { currentUser: unknown }).currentUser = null
      mocks.onAuthStateChanged.mockImplementation(() => () => {})

      const pending = getCurrentIdToken()
      await vi.advanceTimersByTimeAsync(3000)

      await expect(pending).resolves.toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('verification & password-reset wrappers', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.currentUser.emailVerified = false
    // The module captured `auth = getAuth(app)` at import - mutate the
    // exported instance, not a fresh getAuth() call.
    ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
  })

  it('sendPasswordResetEmailWrapper sends the reset email for the address', async () => {
    mocks.sendPasswordResetEmail.mockResolvedValue(undefined)

    await sendPasswordResetEmailWrapper('a@b.com')

    expect(mocks.sendPasswordResetEmail).toHaveBeenCalledTimes(1)
    expect(mocks.sendPasswordResetEmail.mock.calls[0][1]).toBe('a@b.com')
  })

  it('resendVerificationEmail sends the verification email to the current user', async () => {
    mocks.sendEmailVerification.mockResolvedValue(undefined)

    await resendVerificationEmail()

    expect(mocks.sendEmailVerification).toHaveBeenCalledTimes(1)
    expect(mocks.sendEmailVerification.mock.calls[0][0]).toBe(mocks.currentUser)
  })

  it('reloadFirebaseUser reloads and returns the live verification state', async () => {
    const result = await reloadFirebaseUser()

    expect(mocks.currentUser.reload).toHaveBeenCalledTimes(1)
    // The mock's reload flips emailVerified to true - the wrapper must
    // surface the refreshed state, not a stale snapshot.
    expect(result).toEqual({ email: 'a@b.com', emailVerified: true })
  })

  it('reloadFirebaseUser returns null when no user is signed in', async () => {
    ;(firebaseAuth as { currentUser: unknown }).currentUser = null

    expect(await reloadFirebaseUser()).toBeNull()
  })
})

describe('firebaseHasPasswordProvider', () => {
  // The reloadFirebaseUser test above leaves currentUser null without
  // restoring it; put the shared mock user back before each test here.
  beforeEach(() => {
    ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
  })

  const setProviders = (ids: string[] | null) => {
    // The module reads auth.currentUser.providerData live, and the mock's
    // currentUser object is shared, so flip it per test.
    ;(mocks.currentUser as Record<string, unknown>).providerData = ids?.map((id) => ({
      providerId: id,
    }))
  }

  it('is false for a Google-only account', () => {
    setProviders(['google.com'])
    expect(firebaseHasPasswordProvider()).toBe(false)
  })

  it('is true when the password provider is linked', () => {
    setProviders(['google.com', 'password'])
    expect(firebaseHasPasswordProvider()).toBe(true)
  })

  it('is false when no providers are linked', () => {
    setProviders([])
    expect(firebaseHasPasswordProvider()).toBe(false)
  })

  it('is null when no user is signed in', () => {
    ;(firebaseAuth as { currentUser: unknown }).currentUser = null
    expect(firebaseHasPasswordProvider()).toBeNull()
    // Restore the shared mock user for the tests after this one.
    ;(firebaseAuth as { currentUser: unknown }).currentUser = mocks.currentUser
  })
})
