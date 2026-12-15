import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import RunList, { type PublicRun } from './RunList'

const run: PublicRun = {
  run_id: 'run-12345678',
  status: 'completed',
  trigger_source: 'replay',
  input: 'refund order 9',
  output: 'done',
  replay_of: 'orig-12345678',
  tool_verification: { checked: true, tools_called: ['lookup_order'], problems: [] },
  handoff: {
    to_agent: 'Writer',
    role: 'writer',
    task: 'draft the reply',
    context: 'order 9, refund approved',
    constraints: ['under 100 words'],
    expected_output: 'one short email',
  },
  steps: [],
}

describe('RunList batch 2 actions', () => {
  it('shows handoff, verification, replay lineage and fires actions', () => {
    const onReplay = vi.fn()
    const onMakeTest = vi.fn()
    render(<RunList runs={[run]} onReplay={onReplay} onMakeTest={onMakeTest} />)
    expect(screen.getByText(/Replay of orig-123/)).toBeTruthy()
    expect(screen.getByText('Tool claims verified')).toBeTruthy()
    fireEvent.click(screen.getByText('completed'))
    expect(screen.getByTestId('typed-handoff').textContent).toContain('What Writer saw')
    expect(screen.getByTestId('typed-handoff').textContent).toContain('order 9, refund approved')
    fireEvent.click(screen.getByText('Replay run'))
    fireEvent.click(screen.getByText('Make test from run'))
    expect(onReplay).toHaveBeenCalledWith('run-12345678')
    expect(onMakeTest).toHaveBeenCalledWith('run-12345678')
  })
})
