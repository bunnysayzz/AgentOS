/**
 * Runtime env: values the backend serves at /config.js as
 * window.__AGENTOS_ENV__.
 *
 * The built bundle used to read VITE_FIREBASE_* only from build args, so a
 * deploy that passes no build args (Heroku container stack) baked empty
 * values into the bundle and Google sign-in never worked. Runtime values
 * win over build-time values; the build-time values stay as the fallback
 * for local dev, where /config.js is not served.
 */

export function getRuntimeEnv(key: string): string | undefined {
  if (typeof window !== 'undefined') {
    const runtime = (
      window as unknown as { __AGENTOS_ENV__?: Record<string, string | undefined> }
    ).__AGENTOS_ENV__?.[key]?.trim()
    if (runtime) return runtime
  }
  const buildtime = (import.meta.env as Record<string, string | undefined>)[key]?.trim()
  return buildtime || undefined
}

/**
 * API base URL, resolved the same way as every other runtime value:
 * /config.js first (so a split-origin deploy can change the API URL
 * without rebuilding the frontend), then the build-time value, then
 * the same-origin default. The old code threw when VITE_API_URL was
 * empty at build time, which made the runtime value unusable: the
 * bundle never got far enough to read /config.js.
 */
export function getApiBaseUrl(): string {
  return getRuntimeEnv('VITE_API_URL') || '/api/v1'
}

export interface FirebaseWebConfig {
  apiKey: string
  authDomain: string
  projectId: string
  storageBucket: string
  messagingSenderId: string
  appId: string
}

export function getFirebaseWebConfig(): FirebaseWebConfig {
  return {
    apiKey: getRuntimeEnv('VITE_FIREBASE_API_KEY') || '',
    authDomain: getRuntimeEnv('VITE_FIREBASE_AUTH_DOMAIN') || '',
    projectId: getRuntimeEnv('VITE_FIREBASE_PROJECT_ID') || '',
    storageBucket: getRuntimeEnv('VITE_FIREBASE_STORAGE_BUCKET') || '',
    messagingSenderId: getRuntimeEnv('VITE_FIREBASE_MESSAGING_SENDER_ID') || '',
    appId: getRuntimeEnv('VITE_FIREBASE_APP_ID') || '',
  }
}
