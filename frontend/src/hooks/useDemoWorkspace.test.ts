import { describe, expect, it } from 'vitest'
import { shouldRetryDemoWorkspace } from './useDemoWorkspace'

describe('shouldRetryDemoWorkspace', () => {
  it('retries a transient failure once', () => {
    // Cold dyno 503 / network blip at boot must not silently drop the
    // demo workspace from every surface for the whole session.
    expect(shouldRetryDemoWorkspace(0, { response: { status: 503 } })).toBe(true)
    expect(shouldRetryDemoWorkspace(0, new Error('network down'))).toBe(true)
    expect(shouldRetryDemoWorkspace(1, { response: { status: 503 } })).toBe(false)
  })

  it('never retries when demo mode is off (403)', () => {
    // A 403 means the operator turned demo mode off: fail quiet, by design.
    expect(shouldRetryDemoWorkspace(0, { response: { status: 403 } })).toBe(false)
  })
})
