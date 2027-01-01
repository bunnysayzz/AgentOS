import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SuiteDetail from './SuiteDetail'

describe('SuiteDetail linked agent', () => {
  it('preselects the linked agent and names it', () => {
    render(
      <SuiteDetail
        suite={{
          id: 'suite-1',
          agent_id: 'agent-1',
          name: 'Support Hero quality',
          test_cases: [],
          created_at: '2026-12-24T00:00:00Z',
          updated_at: '2026-12-24T00:00:00Z',
        }}
        agents={[
          { id: 'agent-1', name: 'Support Hero' },
          { id: 'agent-2', name: 'Brief Writer' },
        ]}
        runs={[]}
        selectedRunId={null}
        onSelectRun={vi.fn()}
        onAddTestCase={vi.fn()}
        addingTc={false}
        onCreateRun={vi.fn()}
        creatingRun={false}
      />,
    )
    expect(screen.getByTestId('eval-linked-agent')).toHaveTextContent(
      'Linked agent: Support Hero',
    )
    expect(screen.getByLabelText('Agent for new run')).toHaveValue('agent-1')
  })
})

describe('SuiteDetail code evaluators (#539)', () => {
  it('adds a case with a deterministic code check', async () => {
    const onAddTestCase = vi.fn().mockResolvedValue({})
    render(
      <SuiteDetail
        suite={{
          id: 'suite-1', agent_id: null, name: 'Refund checks',
          test_cases: [{
            id: 'case-1', input: 'Refund?', expected_output: '30 days',
            code_evaluators: [{ type: 'contains', value: '30 days' }],
            created_at: '2027-01-01T00:00:00Z',
          }],
          created_at: '2027-01-01T00:00:00Z',
          updated_at: '2027-01-01T00:00:00Z',
        }}
        agents={[]}
        runs={[]}
        selectedRunId={null}
        onSelectRun={vi.fn()}
        onAddTestCase={onAddTestCase}
        addingTc={false}
        onCreateRun={vi.fn()}
        creatingRun={false}
      />,
    )
    expect(screen.getByText('code: contains 30 days')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Test case input…'), {
      target: { value: 'Window?' },
    })
    fireEvent.change(screen.getByLabelText('Code evaluator type'), {
      target: { value: 'contains' },
    })
    fireEvent.change(screen.getByLabelText('Code evaluator value'), {
      target: { value: '14 days' },
    })
    fireEvent.click(screen.getByRole('button', { name: /add test case/i }))
    await waitFor(() => {
      expect(onAddTestCase).toHaveBeenCalledWith(expect.objectContaining({
        input: 'Window?',
        code_evaluators: [{ type: 'contains', value: '14 days' }],
      }))
    })
  })
})
