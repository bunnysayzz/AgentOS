import { describe, expect, it } from 'vitest'
import { plural } from './plural'
import { formatDate, formatDateTime } from './datetime'

describe('plural (#494)', () => {
  it('agrees at 1 and elsewhere', () => {
    expect(plural(1, 'chunk')).toBe('1 chunk')
    expect(plural(1, 'case')).toBe('1 case')
    expect(plural(1, 'entry', 'entries')).toBe('1 entry')
    expect(plural(2, 'entry', 'entries')).toBe('2 entries')
    expect(plural(0, 'case')).toBe('0 cases')
  })
})

describe('datetime (#494)', () => {
  it('renders day-first with a timezone label, never raw UTC ISO', () => {
    const out = formatDateTime('2026-12-29T12:51:17Z')
    expect(out).not.toContain('2026-12-29T')
    expect(out).toContain('29 Dec 2026')
    expect(out.length).toBeGreaterThan('29 Dec 2026'.length)
  })
  it('renders dates day-first', () => {
    expect(formatDate('2026-12-29T12:51:17Z')).toMatch(/29 Dec 2026|30 Dec 2026/)
    expect(formatDate(null)).toBe('-')
  })
})
