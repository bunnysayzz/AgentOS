import { fireEvent, render, screen, waitFor } from '@testing-library/react'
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

describe('RunList fork from step', () => {
  it('offers fork only on forkable steps and fires with the seq', () => {
    const onFork = vi.fn()
    const forkable: PublicRun = {
      ...run,
      forkable_steps: [2],
      steps: [
        { seq: 1, kind: 'model', name: 'model turn 1', status: 'completed' },
        { seq: 2, kind: 'tool', name: 'calculator', status: 'completed', tool_name: 'calculator', trust: 'untrusted_tool_output' },
      ],
    }
    render(<RunList runs={[forkable]} onFork={onFork} />)
    fireEvent.click(screen.getByText('completed'))
    expect(screen.getByText(/untrusted output/)).toBeTruthy()
    const buttons = screen.getAllByText('Fork from here')
    expect(buttons).toHaveLength(1)
    fireEvent.click(buttons[0])
    expect(onFork).toHaveBeenCalledWith('run-12345678', 2)
  })
})

describe('RunList outcome, partial landing and context meter', () => {
  it('accepts, then clears on second click, and shows partial landing plus context estimate', async () => {
    const onOutcome = vi.fn()
      .mockResolvedValueOnce({ ...run, outcome: 'accepted' })
      .mockResolvedValueOnce({ ...run, outcome: null })
    const partial: PublicRun = {
      ...run,
      partial: true,
      landing: {
        reason: 'Budget cap reached, landed with the draft so far.',
        degraded_model: 'small-model',
        next_action: 'Raise the cap or rerun tomorrow.',
      },
      steps: [
        { seq: 1, kind: 'guardrail', name: 'budget envelope', status: 'completed' },
        {
          seq: 2, kind: 'model', name: 'model turn', status: 'completed',
          context_breakdown: {
            system: 100, tools: 50, history: 200, tool_results: 30, retrieval: 20,
            total_estimated: 400, prompt_tokens_reported: 410,
          },
        },
      ],
    }
    render(<RunList runs={[partial]} onOutcome={onOutcome} />)
    expect(screen.getByText('Partial')).toBeTruthy()
    fireEvent.click(screen.getByText('completed'))
    const landing = screen.getByTestId('run-landing')
    expect(landing.textContent).toContain('Budget cap reached')
    expect(landing.textContent).toContain('Finished on small-model')
    expect(landing.textContent).toContain('Raise the cap or rerun tomorrow')
    expect(screen.getByText('Guardrail')).toBeTruthy()
    const meter = screen.getByTestId('context-budget-meter')
    expect(meter.textContent).toContain('System 100')
    expect(meter.textContent).toContain('Tool results 30')
    expect(meter.textContent).toContain('Estimated 400 context tokens')
    expect(meter.textContent).toContain('provider reported 410 prompt tokens')

    fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(onOutcome).toHaveBeenCalledWith('run-12345678', 'accepted', undefined))
    await waitFor(() => expect(screen.getByText(/Marked accepted/)).toBeTruthy())
    fireEvent.change(screen.getByLabelText('Outcome note'), { target: { value: 'Cited every source' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save note' }))
    await waitFor(() => expect(onOutcome).toHaveBeenLastCalledWith('run-12345678', 'accepted', 'Cited every source'))
    fireEvent.click(screen.getByRole('button', { name: 'Accept' }))
    await waitFor(() => expect(onOutcome).toHaveBeenLastCalledWith('run-12345678', null, undefined))
  })

  it('shows no outcome buttons on a running run', () => {
    render(<RunList runs={[{ ...run, status: 'running' }]} onOutcome={vi.fn()} />)
    fireEvent.click(screen.getByText('running'))
    expect(screen.queryByTestId('run-outcome')).toBeNull()
  })
})
