import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { useOverlay } from './useOverlay'

function Panel({ label }: { label: string }) {
  const { panelRef } = useOverlay({ onClose: vi.fn() })
  return (
    <div ref={panelRef}>
      <button type="button">{label}</button>
    </div>
  )
}

describe('useOverlay scroll lock', () => {
  afterEach(() => {
    document.body.style.overflow = ''
    document.body.style.overscrollBehavior = ''
    document.documentElement.style.overflow = ''
    document.documentElement.style.overscrollBehavior = ''
  })

  it('locks body and documentElement, restores prior values on close', () => {
    document.body.style.overflow = 'auto'
    document.documentElement.style.overflow = 'scroll'
    const { unmount } = render(<Panel label="one" />)
    expect(screen.getByRole('button', { name: 'one' })).toBeInTheDocument()
    expect(document.body.style.overflow).toBe('hidden')
    expect(document.body.style.overscrollBehavior).toBe('none')
    expect(document.documentElement.style.overflow).toBe('hidden')
    expect(document.documentElement.style.overscrollBehavior).toBe('none')
    unmount()
    expect(document.body.style.overflow).toBe('auto')
    expect(document.body.style.overscrollBehavior).toBe('')
    expect(document.documentElement.style.overflow).toBe('scroll')
    expect(document.documentElement.style.overscrollBehavior).toBe('')
  })

  it('stays locked until the last stacked overlay closes', () => {
    const first = render(<Panel label="first" />)
    const second = render(<Panel label="second" />)
    expect(document.documentElement.style.overflow).toBe('hidden')
    second.unmount()
    expect(document.body.style.overflow).toBe('hidden')
    expect(document.documentElement.style.overflow).toBe('hidden')
    first.unmount()
    expect(document.body.style.overflow).toBe('')
    expect(document.documentElement.style.overflow).toBe('')
  })
})
