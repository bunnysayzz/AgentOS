import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Palette from './Palette'

describe('Palette node-types states', () => {
  it('shows loading, not an empty registry, while node types load', () => {
    render(<Palette nodeTypes={[]} onPick={vi.fn()} loading />)
    expect(screen.getByTestId('palette-loading')).toBeInTheDocument()
    expect(screen.queryByText('No node types available yet.')).not.toBeInTheDocument()
  })

  it('shows the failure with a retry instead of an empty palette', () => {
    const onRetry = vi.fn()
    render(<Palette nodeTypes={[]} onPick={vi.fn()} error onRetry={onRetry} />)
    expect(screen.getByTestId('palette-error')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('read-only footer does not say click or drag to edit (#535)', () => {
    render(<Palette nodeTypes={[]} onPick={vi.fn()} disabled readOnly />)
    const footer = screen.getByTestId('palette-footer')
    expect(footer).toHaveTextContent('Read-only')
    expect(footer.textContent).not.toMatch(/drag|click to add/i)
  })

  it('editable footer keeps the drag and click guidance', () => {
    render(<Palette nodeTypes={[]} onPick={vi.fn()} />)
    expect(screen.getByTestId('palette-footer')).toHaveTextContent(
      'Drag a node onto the canvas, or click to add it.',
    )
  })

  it('renders real node types grouped', () => {
    render(
      <Palette
        nodeTypes={[
          {
            type: 'tool',
            label: 'Tool',
            group: 'Data',
            available: true,
          } as never,
        ]}
        onPick={vi.fn()}
      />,
    )
    expect(screen.getByText('Data')).toBeInTheDocument()
    expect(screen.getByText('Tool')).toBeInTheDocument()
  })
})
