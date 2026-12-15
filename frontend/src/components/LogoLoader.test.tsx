import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { LogoLoader } from './LogoLoader'

describe('LogoLoader', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders the logo mark with five tiles and two eyes', () => {
    const { container } = render(<LogoLoader />)
    expect(screen.getByRole('status', { name: 'Loading' })).toBeTruthy()
    expect(container.querySelectorAll('.logo-loader__tile')).toHaveLength(5)
    expect(container.querySelectorAll('.logo-loader__eye')).toHaveLength(2)
    expect(container.querySelector('.logo-loader__head')).toBeTruthy()
    expect(container.querySelector('.logo-loader__platform-top')).toBeTruthy()
    expect(container.querySelector('img')).toBeNull()
  })

  it('shows no fake percent and no cycling status text', () => {
    const { container } = render(<LogoLoader label="Loading" />)
    expect(container.textContent).not.toContain('%')
    expect(container.textContent?.trim()).toBe('')
  })

  it('schedules no timers, so there is no artificial delay or minimum display', () => {
    vi.useFakeTimers()
    render(<LogoLoader />)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('uses an indeterminate bar and never spins', () => {
    const { container } = render(<LogoLoader />)
    const bar = container.querySelector('.logo-loader__bar')
    expect(bar).toBeTruthy()
    expect(bar?.getAttribute('aria-hidden')).toBe('true')
    expect(container.innerHTML).not.toContain('animate-spin')
    expect(container.querySelector('[role="progressbar"]')).toBeNull()
  })

  it('staggers the tile sequence with CSS delays only', () => {
    const { container } = render(<LogoLoader />)
    const delays = Array.from(container.querySelectorAll('.logo-loader__tile')).map((tile) =>
      (tile as HTMLElement).style.getPropertyValue('--tile-delay'),
    )
    expect(delays).toEqual(['0.0s', '0.5s', '1.0s', '1.5s', '2.0s'])
  })
})
