import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render } from '@testing-library/react'
import { ListErrorCard, StaleBadge } from './StaleBadge'

describe('StaleBadge', () => {
  it('says the data is cached and retries on click', () => {
    const onRetry = vi.fn()
    const { getByText, getByRole } = render(<StaleBadge onRetry={onRetry} />)
    expect(getByText(/Showing cached data/)).not.toBeNull()
    fireEvent.click(getByRole('button', { name: /Retry/ }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('renders without a retry button when no retry is offered', () => {
    const { queryByRole } = render(<StaleBadge />)
    expect(queryByRole('button')).toBeNull()
  })
})

describe('ListErrorCard', () => {
  it('shows the title and a retry button, never an empty-state title', () => {
    const onRetry = vi.fn()
    const { getByText, getByRole } = render(
      <ListErrorCard title="Could not load agents" onRetry={onRetry} />,
    )
    expect(getByText('Could not load agents')).not.toBeNull()
    expect(getByText(/server could not be reached/)).not.toBeNull()
    fireEvent.click(getByRole('button', { name: /Try again/ }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('renders without a retry button when no retry is offered', () => {
    const { queryByRole } = render(<ListErrorCard title="Could not load agents" />)
    expect(queryByRole('button')).toBeNull()
  })
})
