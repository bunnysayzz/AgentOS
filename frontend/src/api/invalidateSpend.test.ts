import { describe, expect, it, vi } from 'vitest'
import { invalidateSpend } from './invalidateSpend'

describe('invalidateSpend (#435)', () => {
  it('marks every usage surface stale after a run', () => {
    const qc = { invalidateQueries: vi.fn() }
    invalidateSpend(qc as never, 'ws-1')
    const keys = qc.invalidateQueries.mock.calls.map((c) => c[0].queryKey)
    expect(keys).toContainEqual(['dashboard-stats'])
    expect(keys).toContainEqual(['budget', 'ws-1'])
    expect(keys).toContainEqual(['budget-breakdown', 'ws-1'])
    expect(keys).toContainEqual(['budget-costs', 'ws-1'])
    expect(keys).toContainEqual(['recent-executions', 'ws-1'])
    expect(keys).toContainEqual(['telemetry-stats', 'ws-1'])
    expect(keys).toContainEqual(['quality-annotations', 'ws-1'])
    expect(keys).toContainEqual(['quality-summary', 'ws-1'])
  })
})
