import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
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
