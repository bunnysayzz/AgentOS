import { describe, expect, it } from 'vitest'
import { formatDurationMs } from './duration'

describe('formatDurationMs (#470)', () => {
  it('formats ms, seconds and long durations with a space', () => {
    expect(formatDurationMs(850)).toBe('850 ms')
    expect(formatDurationMs(2400)).toBe('2.4 s')
    expect(formatDurationMs(19976)).toBe('20 s')
    expect(formatDurationMs(0)).toBe('0 ms')
    expect(formatDurationMs(null)).toBe('-')
    expect(formatDurationMs(undefined)).toBe('-')
  })
})
