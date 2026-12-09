import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  chunkReloadFlagKey,
  loadChunkWithRetry,
  tryReloadOnce,
} from './lazyWithRetry'

// Route chunks load on navigation (Providers, Keys & Secrets), and a
// failed import used to blank the app (bugs 6, 9). The loader retries
// once, then reloads the tab once for a stale post-deploy chunk, and
// never reload-loops on a genuinely broken chunk.
describe('loadChunkWithRetry', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
  })

  it('resolves on the first try and calls the import once', async () => {
    const mod = { default: () => null }
    const importFn = vi.fn().mockResolvedValue(mod)

    await expect(loadChunkWithRetry(importFn)).resolves.toBe(mod)
    expect(importFn).toHaveBeenCalledTimes(1)
  })

  it('retries once after a transient failure and resolves', async () => {
    const mod = { default: () => null }
    const importFn = vi
      .fn()
      .mockRejectedValueOnce(new Error('Failed to fetch dynamically imported module'))
      .mockResolvedValueOnce(mod)

    await expect(loadChunkWithRetry(importFn)).resolves.toBe(mod)
    expect(importFn).toHaveBeenCalledTimes(2)
  })

  it('reloads the tab once on a persistent failure and never resolves', async () => {
    const reload = vi.fn()
    const originalLocation = window.location
    Object.defineProperty(window, 'location', {
      value: { reload },
      configurable: true,
    })
    try {
      const importFn = vi
        .fn()
        .mockRejectedValue(
          new Error(
            'Failed to fetch dynamically imported module: https://example.com/assets/Providers-abc123.js',
          ),
        )

      const pending = loadChunkWithRetry(importFn)
      // The retry waits 500ms before the second attempt, so wait past
      // it: the reload fires only after the retry fails too.
      await new Promise((resolve) => setTimeout(resolve, 700))
      expect(reload).toHaveBeenCalledTimes(1)
      expect(importFn).toHaveBeenCalledTimes(2)
      // The reload path never resolves: the page is navigating away.
      const raced = await Promise.race([
        pending.then(() => 'resolved'),
        new Promise((resolve) => setTimeout(() => resolve('still-pending'), 50)),
      ])
      expect(raced).toBe('still-pending')
      void pending
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        configurable: true,
      })
    }
  })

  it('throws to the boundary instead of reload-looping on the same chunk', async () => {
    const reload = vi.fn()
    const originalLocation = window.location
    Object.defineProperty(window, 'location', {
      value: { reload },
      configurable: true,
    })
    try {
      const error = new Error(
        'Failed to fetch dynamically imported module: https://example.com/assets/Providers-abc123.js',
      )
      const importFn = vi.fn().mockRejectedValue(error)

      // First failure: one reload (after the 500ms retry pause).
      const pending = loadChunkWithRetry(importFn)
      await new Promise((resolve) => setTimeout(resolve, 700))
      expect(reload).toHaveBeenCalledTimes(1)
      void pending

      // Same chunk fails again after the reload: no second reload, the
      // error throws so the error boundary can show its card.
      await expect(loadChunkWithRetry(importFn)).rejects.toBe(error)
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        configurable: true,
      })
    }
  })

  it('a successful load clears the flag, so a later failure reloads again', async () => {
    const reload = vi.fn()
    const originalLocation = window.location
    Object.defineProperty(window, 'location', {
      value: { reload },
      configurable: true,
    })
    try {
      const error = new Error(
        'Failed to fetch dynamically imported module: https://example.com/assets/Keys-abc123.js',
      )
      const failing = vi.fn().mockRejectedValue(error)
      const succeeding = vi.fn().mockResolvedValue({ default: () => null })

      const pending = loadChunkWithRetry(failing)
      await new Promise((resolve) => setTimeout(resolve, 700))
      expect(reload).toHaveBeenCalledTimes(1)
      void pending

      await expect(loadChunkWithRetry(succeeding)).resolves.toBeDefined()

      const pendingAgain = loadChunkWithRetry(failing)
      await new Promise((resolve) => setTimeout(resolve, 700))
      expect(reload).toHaveBeenCalledTimes(2)
      void pendingAgain
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        configurable: true,
      })
    }
  })
})

describe('chunkReloadFlagKey', () => {
  beforeEach(() => {
    sessionStorage.clear()
  })

  it('keys the flag by the failing chunk URL', () => {
    expect(
      chunkReloadFlagKey(
        new Error(
          'Failed to fetch dynamically imported module: https://example.com/assets/Providers-abc123.js',
        ),
      ),
    ).toBe('agentos-chunk-reload:https://example.com/assets/Providers-abc123.js')
  })

  it('falls back to unknown when the message carries no URL', () => {
    expect(chunkReloadFlagKey(new Error('chunk failed'))).toBe(
      'agentos-chunk-reload:unknown',
    )
    expect(chunkReloadFlagKey(null)).toBe('agentos-chunk-reload:unknown')
  })
})

describe('tryReloadOnce', () => {
  let reload: ReturnType<typeof vi.fn>
  let originalLocation: Location

  beforeEach(() => {
    sessionStorage.clear()
    reload = vi.fn()
    originalLocation = window.location
    Object.defineProperty(window, 'location', {
      value: { reload },
      configurable: true,
    })
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', {
      value: originalLocation,
      configurable: true,
    })
  })

  it('reloads the first time and refuses the second time for the same chunk', () => {
    const error = new Error('Failed to fetch dynamically imported module: /assets/X.js')
    expect(tryReloadOnce(error)).toBe(true)
    expect(reload).toHaveBeenCalledTimes(1)
    expect(tryReloadOnce(error)).toBe(false)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('reloads again for a different chunk', () => {
    expect(
      tryReloadOnce(new Error('Failed to fetch dynamically imported module: /assets/A.js')),
    ).toBe(true)
    expect(
      tryReloadOnce(new Error('Failed to fetch dynamically imported module: /assets/B.js')),
    ).toBe(true)
    expect(reload).toHaveBeenCalledTimes(2)
  })
})
