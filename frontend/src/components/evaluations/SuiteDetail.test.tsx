import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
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
