import { describe, expect, it } from 'vitest'
import { formatCostUsd } from './cost'

describe('formatCostUsd (#440)', () => {
  it('keeps micro-cost precision instead of rounding to $0.0000', () => {
    expect(formatCostUsd(0.000005)).toBe('$0.000005')
    expect(formatCostUsd(0.000006)).toBe('$0.000006')
    expect(formatCostUsd(0.000042)).toBe('$0.000042')
    expect(formatCostUsd(0.000019)).toBe('$0.000019')
  })

  it('never renders a real cost as zero', () => {
    expect(formatCostUsd(0.0000001)).toBe('<$0.000001')
    expect(formatCostUsd(0)).toBe('$0.00')
  })

  it('trims trailing zeros and uses cents at cent scale', () => {
    expect(formatCostUsd(0.00002)).toBe('$0.00002')
    expect(formatCostUsd(0.02)).toBe('$0.02')
    expect(formatCostUsd(1.5)).toBe('$1.50')
    expect(formatCostUsd(25)).toBe('$25.00')
  })

  it('handles missing values with the caller fallback', () => {
    expect(formatCostUsd(null)).toBe('unknown')
    expect(formatCostUsd(undefined, '-')).toBe('-')
    expect(formatCostUsd(Number.NaN, '')).toBe('')
  })

  it('keeps the sign on negative adjustments', () => {
    expect(formatCostUsd(-0.000005)).toBe('-$0.000005')
    expect(formatCostUsd(-1.5)).toBe('-$1.50')
  })
})
