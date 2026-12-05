import { afterEach, describe, expect, it, vi } from 'vitest'
import { getApiBaseUrl, getFirebaseWebConfig, getRuntimeEnv } from '@/utils/runtimeEnv'

function setRuntimeEnv(values: Record<string, string>) {
  ;(window as unknown as { __AGENTOS_ENV__?: Record<string, string> }).__AGENTOS_ENV__ = values
}

afterEach(() => {
  delete (window as unknown as { __AGENTOS_ENV__?: unknown }).__AGENTOS_ENV__
  vi.unstubAllEnvs()
})

describe('getRuntimeEnv', () => {
  it('prefers the runtime /config.js value over the build-time value', () => {
    vi.stubEnv('VITE_FIREBASE_API_KEY', 'buildtime-key')
    setRuntimeEnv({ VITE_FIREBASE_API_KEY: 'runtime-key' })

    expect(getRuntimeEnv('VITE_FIREBASE_API_KEY')).toBe('runtime-key')
  })

  it('falls back to the build-time value when no runtime config is present', () => {
    vi.stubEnv('VITE_FIREBASE_API_KEY', 'buildtime-key')

    expect(getRuntimeEnv('VITE_FIREBASE_API_KEY')).toBe('buildtime-key')
  })

  it('returns undefined when neither source has a value', () => {
    expect(getRuntimeEnv('VITE_FIREBASE_API_KEY')).toBeUndefined()
  })
})

describe('getApiBaseUrl', () => {
  it('prefers the runtime /config.js value over the build-time value', () => {
    vi.stubEnv('VITE_API_URL', 'http://localhost:8000/api/v1')
    setRuntimeEnv({ VITE_API_URL: 'https://api.example.com/api/v1' })

    expect(getApiBaseUrl()).toBe('https://api.example.com/api/v1')
  })

  it('falls back to the build-time value when no runtime config is present', () => {
    vi.stubEnv('VITE_API_URL', 'http://localhost:8000/api/v1')

    expect(getApiBaseUrl()).toBe('http://localhost:8000/api/v1')
  })

  it('defaults to the same-origin /api/v1 when nothing is configured', () => {
    vi.stubEnv('VITE_API_URL', '')

    expect(getApiBaseUrl()).toBe('/api/v1')
  })
})

describe('getFirebaseWebConfig', () => {
  it('reads all six Firebase web values from the runtime config', () => {
    setRuntimeEnv({
      VITE_FIREBASE_API_KEY: 'key-1',
      VITE_FIREBASE_AUTH_DOMAIN: 'app.firebaseapp.com',
      VITE_FIREBASE_PROJECT_ID: 'proj-1',
      VITE_FIREBASE_STORAGE_BUCKET: 'proj-1.appspot.com',
      VITE_FIREBASE_MESSAGING_SENDER_ID: '123',
      VITE_FIREBASE_APP_ID: '1:123:web:abc',
    })

    expect(getFirebaseWebConfig()).toEqual({
      apiKey: 'key-1',
      authDomain: 'app.firebaseapp.com',
      projectId: 'proj-1',
      storageBucket: 'proj-1.appspot.com',
      messagingSenderId: '123',
      appId: '1:123:web:abc',
    })
  })
})
