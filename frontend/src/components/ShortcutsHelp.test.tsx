import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ShortcutsHelp from './ShortcutsHelp'

describe('ShortcutsHelp', () => {
  it('opens on ? outside text fields and closes on Esc', () => {
    render(<ShortcutsHelp />)
    expect(screen.queryByText('Keyboard shortcuts')).toBeNull()
    fireEvent.keyDown(window, { key: '?' })
    expect(screen.getByText('Keyboard shortcuts')).toBeTruthy()
    expect(screen.getByText('Open the command palette')).toBeTruthy()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByText('Keyboard shortcuts')).toBeNull()
  })

  it('does not open while typing in an input', () => {
    render(<><input aria-label="x" /><ShortcutsHelp /></>)
    fireEvent.keyDown(screen.getByLabelText('x'), { key: '?' })
    expect(screen.queryByText('Keyboard shortcuts')).toBeNull()
  })
})
