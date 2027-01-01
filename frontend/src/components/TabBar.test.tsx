import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import TabBar from './TabBar'
import { UserIcon } from './Icons'

describe('TabBar', () => {
  it('is content-sized, not full width, even with one tab', () => {
    render(<TabBar tabs={[{ id: 'servers', label: 'Your servers' }]} active="servers" onChange={vi.fn()} ariaLabel="MCP sections" />)
    const bar = screen.getByRole('tablist', { name: 'MCP sections' })
    expect(bar).toHaveClass('w-fit')
    expect(bar).not.toHaveClass('w-full')
    expect(screen.getByRole('tab', { name: 'Your servers' })).toHaveClass('h-9')
  })

  it('keeps the icon inline beside the label at a fixed 16px, never stacked above it', () => {
    // Regression: the block svg sat inside the truncating label span,
    // so Settings tabs rendered a huge icon above the text.
    render(
      <TabBar
        tabs={[
          { id: 'profile', label: 'Profile', icon: UserIcon },
          { id: 'security', label: 'Security', icon: UserIcon },
        ]}
        active="profile"
        onChange={vi.fn()}
        ariaLabel="Settings sections"
      />,
    )
    for (const name of ['Profile', 'Security']) {
      const tab = screen.getByRole('tab', { name })
      expect(tab).toHaveClass('h-9', 'inline-flex', 'items-center')
      const svg = tab.querySelector('svg')
      expect(svg).not.toBeNull()
      expect(svg).toHaveAttribute('width', '16')
      expect(svg).toHaveAttribute('height', '16')
      expect(svg).toHaveClass('h-4', 'w-4', 'flex-none')
      // Icon wrapper and label are siblings, icon first: one row.
      const label = screen.getByText(name)
      expect(label.parentElement).toBe(tab)
      expect(svg?.parentElement?.parentElement).toBe(tab)
      const kids = Array.from(tab.children)
      expect(kids.indexOf(svg!.parentElement!)).toBeLessThan(kids.indexOf(label))
    }
  })
  it('marks only the active tab selected and does not scroll the page on rerender', () => {
    const scrollSpy = vi.fn()
    Element.prototype.scrollIntoView = scrollSpy
    const tabs = [
      { id: 'chat', label: 'Chat' },
      { id: 'executions', label: 'Executions' },
    ]
    const { rerender } = render(
      <TabBar tabs={tabs} active="chat" onChange={vi.fn()} ariaLabel="Agent sections" />,
    )
    expect(screen.getByRole('tab', { name: 'Chat' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Executions' })).toHaveAttribute('aria-selected', 'false')
    // A fresh tabs array identity (parent rerender) must not re-run
    // page scrolling; that was the highlight/scroll chase in #436.
    rerender(
      <TabBar tabs={[...tabs]} active="chat" onChange={vi.fn()} ariaLabel="Agent sections" />,
    )
    expect(scrollSpy).not.toHaveBeenCalled()
  })

  it('active tab label is dark on the yellow pill, not white (#458)', () => {
    render(
      <TabBar
        tabs={[{ id: 'a', label: 'Alpha' }, { id: 'b', label: 'Beta' }]}
        active="a"
        onChange={vi.fn()}
        ariaLabel="Sections"
      />,
    )
    expect(screen.getByRole('tab', { name: 'Alpha' })).toHaveClass('text-[#111111]')
    expect(screen.getByRole('tab', { name: 'Alpha' })).not.toHaveClass('text-white')
  })

  it('never scrolls the first tab under the sidebar on mount (#546)', () => {
    // 768px Settings: sidebar 240px, strip starts at x=264 and is
    // 480px wide, first tab 86px. offsetLeft included the sidebar
    // margin, so the old math scrolled ~44px and Profile sat at
    // x=196 under the sidebar. Rect-based math must not scroll.
    const scrollTo = vi.fn()
    HTMLElement.prototype.scrollTo = scrollTo as never
    const rect = (left: number, width: number) =>
      ({ left, right: left + width, width, top: 0, bottom: 36, height: 36, x: left, y: 0, toJSON: () => ({}) }) as DOMRect
    const { rerender } = render(
      <TabBar
        tabs={[{ id: 'profile', label: 'Profile' }, { id: 'security', label: 'Security' }]}
        active="profile"
        onChange={vi.fn()}
        ariaLabel="Settings sections"
      />,
    )
    const bar = screen.getByRole('tablist', { name: 'Settings sections' })
    const tab = screen.getByRole('tab', { name: 'Profile' })
    Object.defineProperty(bar, 'clientWidth', { value: 480, configurable: true })
    Object.defineProperty(bar, 'scrollWidth', { value: 640, configurable: true })
    bar.getBoundingClientRect = () => rect(264, 480)
    tab.getBoundingClientRect = () => rect(268, 86)
    scrollTo.mockClear()
    // Re-run the effect with real geometry: a changed tab signature
    // re-runs the scroll effect with the same active first tab.
    rerender(
      <TabBar
        tabs={[{ id: 'profile', label: 'Profile' }, { id: 'security', label: 'Security' }, { id: 'about', label: 'About' }]}
        active="profile"
        onChange={vi.fn()}
        ariaLabel="Settings sections"
      />,
    )
    expect(scrollTo).not.toHaveBeenCalled()
  })
})
