import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import TabBar from './TabBar'

describe('TabBar', () => {
  it('is content-sized, not full width, even with one tab', () => {
    render(<TabBar tabs={[{ id: 'servers', label: 'Your servers' }]} active="servers" onChange={vi.fn()} ariaLabel="MCP sections" />)
    const bar = screen.getByRole('tablist', { name: 'MCP sections' })
    expect(bar).toHaveClass('w-fit')
    expect(bar).not.toHaveClass('w-full')
    expect(screen.getByRole('tab', { name: 'Your servers' })).toHaveClass('h-8')
  })
})
