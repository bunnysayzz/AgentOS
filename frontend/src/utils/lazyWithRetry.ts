import { lazy, type ComponentType, type LazyExoticComponent } from 'react'

// Lazy route chunks, retried once, then reloaded once.
//
// A route chunk import fails in two ways that a plain React.lazy never
// recovers from. A transient network blip fails the import and the boundary
// shows an error card for a page that would have loaded a moment later.
// Worse, after a deploy the running tab holds the old index.html: the chunk
// hash it asks for no longer exists, so the import 404s on every navigation
// to that page until the tab reloads. Both used to end at the blank black
// page (bugs 6, 9) or, with the root boundary, at an error card the user
// had to recover from by hand. This wrapper retries once after a short
// pause, then reloads the tab once so the browser fetches the fresh
// index.html and chunk manifest. A sessionStorage flag, keyed by the
// failing chunk URL, makes sure a genuinely broken chunk never
// reload-loops: the second consecutive failure for the same chunk throws
// to the boundary instead.

const RELOAD_FLAG_PREFIX = 'agentos-chunk-reload:'

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

// The chunk URL carried in a failed dynamic import's message, used to
// key the reload-once flag. Falls back to 'unknown' when the message
// carries no URL (a bundler error, a blocked request).
export function chunkReloadFlagKey(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error ?? '')
  const url =
    /https?:\/\/[^\s'")]+/.exec(message)?.[0] ?? /\/assets\/[^\s'")]+/.exec(message)?.[0]
  return RELOAD_FLAG_PREFIX + (url ?? 'unknown')
}

function clearChunkReloadFlags(): void {
  try {
    const keys: string[] = []
    for (let i = 0; i < sessionStorage.length; i++) {
      const key = sessionStorage.key(i)
      if (key && key.startsWith(RELOAD_FLAG_PREFIX)) keys.push(key)
    }
    keys.forEach((key) => sessionStorage.removeItem(key))
  } catch {
    // Best effort: a blocked sessionStorage must never break a page load.
  }
}

// Reload the tab at most once per failing chunk. Returns true when the
// reload was started, false when this chunk already used its reload (or
// storage is unavailable): the caller then throws to the error boundary.
export function tryReloadOnce(error: unknown): boolean {
  try {
    const key = chunkReloadFlagKey(error)
    if (sessionStorage.getItem(key)) return false
    sessionStorage.setItem(key, String(Date.now()))
    window.location.reload()
    return true
  } catch {
    return false
  }
}

// The import with the retry and reload-once behaviour above. Exported so
// tests can drive it directly without rendering a lazy component.
export async function loadChunkWithRetry<T>(
  importFn: () => Promise<{ default: T }>,
): Promise<{ default: T }> {
  try {
    const mod = await importFn()
    clearChunkReloadFlags()
    return mod
  } catch {
    // One retry after a short pause: transient network blips recover here.
    await delay(500)
    try {
      const mod = await importFn()
      clearChunkReloadFlags()
      return mod
    } catch (error) {
      // Still failing: the deployed bundle likely changed under this tab.
      // Reload once so the browser fetches the fresh index.html; the
      // guard in tryReloadOnce keeps a broken chunk from reload-looping.
      if (tryReloadOnce(error)) {
        // Never resolve: the page is reloading, and Suspense keeps the
        // loading state on screen until the navigation lands.
        return new Promise<{ default: T }>(() => {})
      }
      throw error
    }
  }
}

// Drop-in replacement for React.lazy on route chunks: same lazy
// component, with the retry and reload-once load behind it.
export function lazyWithRetry<T extends ComponentType<unknown>>(
  importFn: () => Promise<{ default: T }>,
): LazyExoticComponent<T> {
  return lazy(() => loadChunkWithRetry(importFn))
}
