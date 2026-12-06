import { describe, expect, it } from 'vitest'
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
})
