import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/services/api', () => ({
  default: { post: vi.fn() },
}))

import api from '@/services/api'
import { postRunOutcome } from './runOutcome'

describe('postRunOutcome', () => {
  beforeEach(() => vi.clearAllMocks())

  it('posts the outcome to the workspace runs endpoint', async () => {
    ;(api.post as any).mockResolvedValue({ data: { run_id: 'run-1', outcome: 'accepted' } })
    const updated = await postRunOutcome('ws-1', 'run-1', 'accepted')
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/runs/run-1/outcome', { outcome: 'accepted', note: null })
    expect(updated.outcome).toBe('accepted')
  })

  it('posts the note with the verdict', async () => {
    ;(api.post as any).mockResolvedValue({ data: { run_id: 'run-1', outcome: 'rejected', outcome_note: 'Missed the deadline' } })
    const updated = await postRunOutcome('ws-1', 'run-1', 'rejected', 'Missed the deadline')
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/runs/run-1/outcome', { outcome: 'rejected', note: 'Missed the deadline' })
    expect(updated.outcome_note).toBe('Missed the deadline')
  })

  it('clears the mark with null', async () => {
    ;(api.post as any).mockResolvedValue({ data: { run_id: 'run-1', outcome: null } })
    await postRunOutcome('ws-1', 'run-1', null)
    expect(api.post).toHaveBeenCalledWith('/workspaces/ws-1/runs/run-1/outcome', { outcome: null, note: null })
  })
})
