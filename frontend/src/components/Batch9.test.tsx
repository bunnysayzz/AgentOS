import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import FunctionDesignPanel, { DesignBadge, type FunctionDesignReport } from './FunctionDesign'
import RunList, { type PublicRun } from './RunList'
import { AgentHistoryCompare } from './AgentSkills'
import StateVariables from './StateVariables'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(async () => ({ data: [] })),
    post: vi.fn(async () => ({ data: {} })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: null })),
  },
}))

const design: FunctionDesignReport = {
  score: 72,
  grade: 'ok',
  issues: [{
    severity: 'warning',
    code: 'param_no_description',
    message: "Parameter 'limit' has no description.",
    fix: 'Describe its meaning and format.',
  }],
  parameters: [
    { name: 'status', type: 'string', required: true, description: 'Order status', enum: ['open', 'shipped'] },
    { name: 'limit', type: 'integer', required: false, description: '' },
  ],
  metadata: {
    access: 'read',
    destructive: false,
    egress: true,
    approval: 'not required',
    idempotency: 'read, safe to repeat',
    strict_arguments: true,
    error_shape: '{ok: false, error, error_code, retryable, hint}',
    retry: { max_retries: 2, summary: 'Up to 2 retries on transient errors, full jitter, Retry-After honoured.' },
  },
}

describe('FunctionDesignPanel', () => {
  it('shows score, metadata, retry policy, params and issues', () => {
    render(<FunctionDesignPanel design={design} />)
    expect(screen.getByTestId('function-design')).toBeTruthy()
    expect(screen.getByText(/Score 72\/100/)).toBeTruthy()
    expect(screen.getByText('Read tool')).toBeTruthy()
    expect(screen.getByText(/Retry-After honoured/)).toBeTruthy()
    expect(screen.getByText('status')).toBeTruthy()
    expect(screen.getByText(/string \(open \| shipped\)/)).toBeTruthy()
    expect(screen.getByText(/has no description/)).toBeTruthy()
  })

  it('badge carries the score', () => {
    render(<DesignBadge design={design} />)
    expect(screen.getByTestId('design-badge').textContent).toContain('72')
  })
})

describe('RunList save as skill', () => {
  const run: PublicRun = { run_id: 'r1', status: 'completed', input: 'Find pricing', output: 'Done' }

  it('offers save as skill on completed runs only', () => {
    const onSaveSkill = vi.fn()
    render(<RunList runs={[run]} onSaveSkill={onSaveSkill} />)
    fireEvent.click(screen.getByText(/completed/i))
    fireEvent.click(screen.getByText('Save as skill'))
    expect(onSaveSkill).toHaveBeenCalledWith('r1')
  })

  it('hides save as skill on failed runs', () => {
    render(<RunList runs={[{ ...run, status: 'failed' }]} onSaveSkill={vi.fn()} />)
    fireEvent.click(screen.getByText(/failed/i))
    expect(screen.queryByText('Save as skill')).toBeNull()
  })
})

describe('AgentHistoryCompare', () => {
  it('diffs current against a stored version', () => {
    render(
      <AgentHistoryCompare
        agent={{
          id: 'a1', name: 'Researcher', version: 2,
          system_prompt: 'new prompt', model_name: 'mistral-large',
          config_history: [{
            version: 1,
            changed_fields: ['system_prompt'],
            recorded_at: '2026-12-24T00:00:00Z',
            snapshot: {
              id: 'a1', name: 'Researcher',
              system_prompt: 'old prompt', model_name: 'mistral-large',
            },
          }],
        }}
      />,
    )
    expect(screen.getByTestId('agent-history')).toBeTruthy()
    expect(screen.getByText('old prompt')).toBeTruthy()
    expect(screen.getByText('new prompt')).toBeTruthy()
    expect(screen.getByText(/changed system_prompt/)).toBeTruthy()
  })

  it('explains empty history', () => {
    render(<AgentHistoryCompare agent={{ id: 'a1', name: 'New' }} />)
    expect(screen.getByText(/No previous versions/)).toBeTruthy()
  })
})

describe('StateVariables compact (canvas panel)', () => {
  it('renders declared variables in compact mode', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <StateVariables
          wsId="ws1"
          compact
          workflow={{ id: 'wf1', dag_definition: { state_keys: [{ key: 'stage', type: 'string' }] } }}
        />
      </QueryClientProvider>,
    )
    expect(screen.getByTestId('state-variables')).toBeTruthy()
    expect(screen.getByDisplayValue('stage')).toBeTruthy()
  })
})
