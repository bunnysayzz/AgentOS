import { describe, expect, it } from 'vitest'
import { forecastLabel, trifectaLabel } from './AgentImprovements'

describe('forecastLabel', () => {
  it('shows range and sample count', () => {
    expect(
      forecastLabel({
        p50_cost_usd: 0.04, p90_cost_usd: 0.11, sample_count: 23,
        confidence: 'high', basis: 'agent_model', price_known: true,
        over_budget: false,
      }),
    ).toContain('23 past runs')
  })

  it('never invents a price', () => {
    expect(
      forecastLabel({
        p50_cost_usd: null, p90_cost_usd: null, sample_count: 0,
        confidence: 'low', basis: 'cold_start', price_known: false,
        over_budget: false,
      }),
    ).toContain('Price unknown')
  })
})

describe('trifectaLabel', () => {
  it('names the full trifecta plainly', () => {
    expect(trifectaLabel('trifecta')).toContain('All three legs present')
    expect(trifectaLabel('watch')).toContain('Two of three')
    expect(trifectaLabel('ok')).toContain('No trifecta')
  })
})
