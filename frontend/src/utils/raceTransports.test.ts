import { describe, expect, it, vi } from 'vitest'
import { raceTransports } from './raceTransports'

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('raceTransports', () => {
  it('resolves with the primary when it lands before the stagger, without starting the fallback', async () => {
    const fallback = vi.fn(async () => 'fallback')
    const result = await raceTransports(async () => 'primary', fallback, { staggerMs: 4000 })
    expect(result).toBe('primary')
    expect(fallback).not.toHaveBeenCalled()
  })

  it('starts the fallback once the primary is slow and takes whichever lands first', async () => {
    vi.useFakeTimers()
    try {
      const primary = deferred<string>()
      const fallbackResult = deferred<string>()
      const fallback = vi.fn(() => fallbackResult.promise)
      const pending = raceTransports(() => primary.promise, fallback, { staggerMs: 4000 })
      await vi.advanceTimersByTimeAsync(4000)
      expect(fallback).toHaveBeenCalledTimes(1)
      primary.resolve('primary')
      await expect(pending).resolves.toBe('primary')
    } finally {
      vi.useRealTimers()
    }
  })

  it('takes the fallback value when the primary never lands', async () => {
    vi.useFakeTimers()
    try {
      const primary = deferred<string>()
      const pending = raceTransports(
        () => primary.promise,
        async () => 'fallback',
        { staggerMs: 100 },
      )
      await vi.advanceTimersByTimeAsync(100)
      await expect(pending).resolves.toBe('fallback')
    } finally {
      vi.useRealTimers()
    }
  })

  it('starts the fallback at once when the primary fails fast', async () => {
    const fallback = vi.fn(async () => 'fallback')
    const result = await raceTransports(
      async () => {
        throw new Error('graphql down')
      },
      fallback,
    )
    expect(result).toBe('fallback')
    expect(fallback).toHaveBeenCalledTimes(1)
  })

  it('rejects with the primary error (carrying the fallback error) when both fail', async () => {
    const fallbackError = new Error('rest down')
    await expect(
      raceTransports(
        async () => {
          throw new Error('graphql down')
        },
        async () => {
          throw fallbackError
        },
      ),
    ).rejects.toMatchObject({
      message: 'graphql down',
      fallbackError,
    })
  })

  it('fails at once on a fatal primary error without starting the fallback', async () => {
    const fallback = vi.fn(async () => 'fallback')
    const fatal = Object.assign(new Error('unauthenticated'), { response: { status: 401 } })
    await expect(
      raceTransports(
        async () => {
          throw fatal
        },
        fallback,
        { isFatalError: (e) => (e as { response?: { status?: number } })?.response?.status === 401 },
      ),
    ).rejects.toBe(fatal)
    expect(fallback).not.toHaveBeenCalled()
  })
})
