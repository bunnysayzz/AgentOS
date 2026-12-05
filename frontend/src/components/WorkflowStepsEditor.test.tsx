import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import WorkflowStepsEditor, { dagToSteps, stepsToDag, type WorkflowStep } from './WorkflowStepsEditor'

describe('stepsToDag / dagToSteps', () => {
  it('builds a linear chain of nodes and edges', () => {
    const steps: WorkflowStep[] = [
      { id: 'step-1', type: 'agent', name: 'Research', config: '' },
      { id: 'step-2', type: 'tool', name: 'Slack', config: '{"channel": "#general"}' },
    ]
    const dag = stepsToDag(steps)
    expect(dag).toEqual({
      nodes: [
        { id: 'step-1', type: 'agent', name: 'Research' },
        { id: 'step-2', type: 'tool', name: 'Slack', config: { channel: '#general' } },
      ],
      edges: [{ source: 'step-1', target: 'step-2' }],
    })
    expect(dagToSteps(dag)).toEqual([
      { id: 'step-1', type: 'agent', name: 'Research', config: '' },
      { id: 'step-2', type: 'tool', name: 'Slack', config: '{\n  "channel": "#general"\n}' },
    ])
  })

  it('returns null for no named steps and an empty list for a missing DAG', () => {
    expect(stepsToDag([{ id: 'step-1', type: 'agent', name: '  ', config: '' }])).toBeNull()
    expect(dagToSteps(null)).toEqual([])
    expect(dagToSteps({ nodes: [] })).toEqual([])
  })
})

describe('WorkflowStepsEditor', () => {
  it('adds, reorders and removes steps', () => {
    let steps: WorkflowStep[] = []
    const onChange = vi.fn((next: WorkflowStep[]) => { steps = next })
    const { rerender } = render(<WorkflowStepsEditor steps={steps} onChange={onChange} />)

    fireEvent.click(screen.getByRole('button', { name: /add step/i }))
    expect(onChange).toHaveBeenCalledWith([{ id: 'step-1', type: 'agent', name: '', config: '' }])

    steps = [{ id: 'step-1', type: 'agent', name: 'First', config: '' }, { id: 'step-2', type: 'tool', name: 'Second', config: '' }]
    rerender(<WorkflowStepsEditor steps={steps} onChange={onChange} />)
    fireEvent.click(screen.getAllByTitle('Move down')[0])
    expect(steps[0].name).toBe('Second')
    fireEvent.click(screen.getAllByTitle('Remove step')[1])
    expect(steps).toHaveLength(1)
  })
})
