import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import CanvasHelp from './CanvasHelp'

describe('CanvasHelp', () => {
  it('covers nodes, edges, templates, test runs, cost and state', () => {
    render(<CanvasHelp />)
    for (const heading of ['Nodes', 'Edges and branches', 'Templates', 'Test runs', 'Cost', 'State between nodes']) {
      expect(screen.getByText(heading)).toBeInTheDocument()
    }
    expect(screen.getByTestId('canvas-help')).toHaveTextContent('{{trigger.form.name}}')
    expect(screen.getByTestId('canvas-help')).toHaveTextContent('{{static.key}}')
    expect(screen.getByTestId('canvas-help')).toHaveTextContent('{{state.key}}')
  })
})
