import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import RunInspector from './RunInspector'

describe('RunInspector telemetry link', () => {
  it('links to the events tab filtered to this run', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="completed"
          usage={{ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.001 }}
          liveEvents={[]}
          trace={null}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    const link = screen.getByRole('link', { name: 'View in Telemetry' })
    expect(link).toHaveAttribute('href', '/telemetry?tab=events&run=run-abc-123')
  })

  it('shows no telemetry link before any run exists', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId={null}
          status={null}
          usage={null}
          liveEvents={[]}
          trace={null}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    expect(screen.queryByRole('link', { name: 'View in Telemetry' })).not.toBeInTheDocument()
  })

  it('shows Approve/Reject when paused and a decision handler is wired', () => {
    const onDecision = vi.fn()
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="paused"
          usage={null}
          liveEvents={[{ type: 'run_paused', run_id: 'run-abc-123', status: 'paused' }]}
          trace={null}
          traceLoading={false}
          targetLabel="an agent"
          onDecision={onDecision}
        />
      </MemoryRouter>,
    )

    expect(screen.getByText('Paused, waiting for approval')).toBeInTheDocument()
    const approve = screen.getByTestId('run-inspector-approve')
    expect(approve).toBeInTheDocument()
    expect(screen.getByTestId('run-inspector-reject')).toBeInTheDocument()
    approve.click()
    expect(onDecision).toHaveBeenCalledWith('approve')
  })

  it('shows no Approve/Reject when paused and no decision handler is wired', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="paused"
          usage={null}
          liveEvents={[{ type: 'run_paused', run_id: 'run-abc-123', status: 'paused' }]}
          trace={null}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    expect(screen.getByText('Paused, waiting for approval')).toBeInTheDocument()
    expect(screen.queryByTestId('run-inspector-approve')).not.toBeInTheDocument()
  })

  it('says the stored trace is missing when its fetch failed', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="completed"
          usage={{ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.001 }}
          liveEvents={[{ type: 'run_completed', run_id: 'run-abc-123', status: 'completed' }]}
          trace={null}
          traceLoading={false}
          traceFailed
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    expect(screen.getByText('Full trace unavailable, showing live events.')).toBeInTheDocument()
    expect(screen.queryByText('Stored trace')).not.toBeInTheDocument()
  })
})

describe('RunInspector header usage', () => {
  const failedTrace = {
    run_id: 'run-abc-123',
    status: 'failed',
    steps: [
      {
        seq: 1,
        kind: 'model',
        name: 'model turn 1',
        status: 'completed',
        prompt_tokens: 90,
        completion_tokens: 18,
        cost_usd: 0,
      },
    ],
  }

  it('shows the stored trace total when the live run row says 0 (failed run)', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="failed"
          usage={{ prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, cost_usd: 0 }}
          liveEvents={[{ type: 'run_failed', run_id: 'run-abc-123', status: 'failed', error: 'All providers unavailable' }]}
          trace={failedTrace}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    const header = screen.getByTestId('run-usage')
    expect(header).toHaveTextContent('108 tokens')
    expect(header).toHaveTextContent('90 in · 18 out')
  })

  it('keeps the live usage when no trace is stored yet', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="completed"
          usage={{ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.001 }}
          liveEvents={[]}
          trace={null}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('run-usage')).toHaveTextContent('15 tokens')
  })

  it('keeps the live cost even when step costs sum differently', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="completed"
          usage={{ prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 }}
          liveEvents={[{ type: 'run_completed', run_id: 'run-abc-123', status: 'completed' }]}
          trace={{
            run_id: 'run-abc-123',
            status: 'completed',
            usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150, cost_usd: 0.002 },
            steps: [
              { seq: 1, kind: 'tool', name: 'web-search', status: 'completed', prompt_tokens: 40, completion_tokens: 10, cost_usd: 0.001 },
              { seq: 2, kind: 'model', name: 'model turn 1', status: 'completed', prompt_tokens: 60, completion_tokens: 40, cost_usd: 0.0005 },
            ],
          }}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    const header = screen.getByTestId('run-usage')
    expect(header).toHaveTextContent('150 tokens')
    expect(header).toHaveTextContent('$0.002')
  })

  it('keeps the live usage when the stored trace has no steps', () => {
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="failed"
          usage={{ prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, cost_usd: 0.001 }}
          liveEvents={[]}
          trace={{ run_id: 'run-abc-123', status: 'failed', steps: [] }}
          traceLoading={false}
          targetLabel="an agent"
        />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('run-usage')).toHaveTextContent('15 tokens')
  })
})

describe('RunInspector approval edit args', () => {
  const trace = {
    run_id: 'run-abc-123',
    status: 'awaiting_approval',
    steps: [],
    pending_approval: {
      tool: 'send-email',
      args: { to: 'a@example.com', subject: 'hi' },
      reason: 'injection policy: untrusted tool output seen',
    },
  }

  it('shows exact pending args and sends edited args on edit approve', () => {
    const onDecision = vi.fn()
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="awaiting_approval"
          usage={null}
          liveEvents={[]}
          trace={trace}
          traceLoading={false}
          targetLabel="an agent"
          onDecision={onDecision}
        />
      </MemoryRouter>,
    )
    expect(screen.getByText(/Approval needed/)).toBeInTheDocument()
    expect(screen.getByText(/injection policy/)).toBeInTheDocument()
    const box = screen.getByTestId('approval-edited-args') as HTMLTextAreaElement
    expect(JSON.parse(box.value)).toEqual({ to: 'a@example.com', subject: 'hi' })
    fireEvent.change(box, { target: { value: '{"to":"b@example.com","subject":"fixed"}' } })
    fireEvent.click(screen.getByTestId('run-inspector-edit-approve'))
    expect(onDecision).toHaveBeenCalledWith('edit', { to: 'b@example.com', subject: 'fixed' })
  })

  it('long tool names break instead of overflowing the approval card (#378)', () => {
    const longTool = 'a_very_long_unbroken_tool_name_that_would_overflow_a_phone'
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="awaiting_approval"
          usage={null}
          liveEvents={[]}
          trace={{ ...trace, pending_approval: { ...trace.pending_approval, tool: longTool } }}
          traceLoading={false}
          targetLabel="an agent"
          onDecision={vi.fn()}
        />
      </MemoryRouter>,
    )
    expect(screen.getByText(longTool).className).toContain('break-all')
    expect(screen.getByTestId('approval-card').className).toBeTruthy()
  })

  it('rejects invalid JSON locally and does not call the decision', () => {
    const onDecision = vi.fn()
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="awaiting_approval"
          usage={null}
          liveEvents={[]}
          trace={trace}
          traceLoading={false}
          targetLabel="an agent"
          onDecision={onDecision}
        />
      </MemoryRouter>,
    )
    fireEvent.change(screen.getByTestId('approval-edited-args'), { target: { value: 'not json' } })
    fireEvent.click(screen.getByTestId('run-inspector-edit-approve'))
    expect(screen.getByRole('alert')).toHaveTextContent('valid JSON')
    expect(onDecision).not.toHaveBeenCalled()
  })
})

describe('RunInspector partial, outcome and context meter', () => {
  it('shows landing, context estimate and marks the outcome', async () => {
    const onOutcome = vi.fn().mockResolvedValue({ run_id: 'run-abc-123', status: 'completed', outcome: 'rejected' })
    render(
      <MemoryRouter>
        <RunInspector
          runId="run-abc-123"
          status="completed"
          usage={null}
          liveEvents={[]}
          trace={{
            run_id: 'run-abc-123',
            status: 'completed',
            partial: true,
            landing: { reason: 'Cap reached.', degraded_model: 'small-model', next_action: 'Rerun with a higher cap.' },
            steps: [{
              seq: 1, kind: 'model', name: 'turn', status: 'completed',
              context_breakdown: { system: 10, history: 90, total_estimated: 100, prompt_tokens_reported: 98 },
            }],
          }}
          traceLoading={false}
          targetLabel="an agent"
          onOutcome={onOutcome}
        />
      </MemoryRouter>,
    )
    expect(screen.getByText('Partial')).toBeInTheDocument()
    expect(screen.getByTestId('run-landing')).toHaveTextContent('Cap reached.')
    expect(screen.getByTestId('run-landing')).toHaveTextContent('Rerun with a higher cap.')
    expect(screen.getByTestId('context-budget-meter')).toHaveTextContent('Estimated 100 context tokens')
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    await waitFor(() => expect(onOutcome).toHaveBeenCalledWith('rejected', undefined))
    await waitFor(() => expect(screen.getByText(/Marked rejected/)).toBeInTheDocument())
  })
})
