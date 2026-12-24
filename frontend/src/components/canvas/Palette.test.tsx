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
