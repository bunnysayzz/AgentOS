import { describe, expect, it } from 'vitest'
import { runsToCsv } from './runsCsv'
import type { PublicRun } from '@/components/RunList'

describe('runsToCsv', () => {
  it('writes header plus one quoted row per run', () => {
    const csv = runsToCsv([{
      run_id: 'r1', agent_name: 'Reviewer', status: 'completed',
      trigger_source: 'manual', created_at: '2026-12-27T10:00:00Z',
      usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.001 },
      duration_ms: 1200, outcome: 'rejected', outcome_note: 'Missed "deadline", again',
      input: 'hi, there', output: 'done', error_message: null,
    } as PublicRun])
    const lines = csv.trimEnd().split('\r\n')
    expect(lines[0]).toContain('run_id,agent_name,status')
    expect(lines[1]).toContain('r1,Reviewer,completed,manual')
    expect(lines[1]).toContain('"Missed ""deadline"", again"')
    expect(lines[1]).toContain('"hi, there"')
  })

  it('neutralises spreadsheet formulas in run text', () => {
    const csv = runsToCsv([{ run_id: 'r2', status: 'completed', input: '=SUM(A1:A9)' } as PublicRun])
    expect(csv).toContain("'=SUM(A1:A9)")
  })
})
