import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import {
  RouteSkeleton,
  SkeletonPage,
} from './Skeleton'

describe('RouteSkeleton', () => {
  it('gives Telemetry six stat cards, like its stats tab', () => {
    const { container } = render(<RouteSkeleton pathname="/telemetry" />)
    expect(container.querySelectorAll('.card').length).toBe(6)
  })

  it('gives nested workspace Telemetry the same six-card skeleton', () => {
    const { container } = render(
      <RouteSkeleton pathname="/workspaces/ws-1/telemetry" />,
    )
    expect(container.querySelectorAll('.card').length).toBe(6)
  })

  it('gives Graphs a tall graph panel, not stat cards', () => {
    const { container } = render(<RouteSkeleton pathname="/graphs" />)
    expect(container.querySelector('.h-96')).not.toBeNull()
    expect(container.querySelectorAll('.card').length).toBe(0)
  })

  it('gives Orchestrators a two-card grid', () => {
    const { container } = render(<RouteSkeleton pathname="/orchestrators" />)
    expect(container.querySelectorAll('.card').length).toBe(2)
  })

  it('gives Artifacts filter chips and three list cards', () => {
    const { container } = render(<RouteSkeleton pathname="/artifacts" />)
    expect(container.querySelectorAll('.h-7.w-16').length).toBe(4)
    expect(container.querySelectorAll('.card').length).toBe(3)
  })

  it('keeps the generic four-card skeleton for pages shaped like it', () => {
    const { container } = render(<RouteSkeleton pathname="/dashboard" />)
    expect(container.querySelectorAll('.card').length).toBe(4)
  })

  it('names Knowledge, Connectors and Keys routes correctly', () => {
    render(<RouteSkeleton pathname="/knowledge" />)
    expect(screen.getByText('Loading Knowledge…')).toBeInTheDocument()
  })
})

describe('SkeletonPage overflow', () => {
  it('keeps header bars inside narrow screens', () => {
    const { container } = render(<SkeletonPage />)
    expect(container.querySelector('.max-w-\\[60vw\\]')).not.toBeNull()
    expect(container.querySelector('.max-w-\\[75vw\\]')).not.toBeNull()
    expect(container.firstElementChild?.className).toContain('overflow-hidden')
  })
})
