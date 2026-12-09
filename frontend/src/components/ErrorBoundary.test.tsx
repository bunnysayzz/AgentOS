import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ErrorBoundary from './ErrorBoundary'

// A render error with no boundary above it unmounts the whole React tree
// and leaves the blank black page from the Dec 9 test-app runs (bugs 1, 6,
// 9). The boundary must catch it and show a card with a way back instead.
describe('ErrorBoundary', () => {
  beforeEach(() => {
    // React logs the caught error; keep the test output readable.
    vi.spyOn(console, 'error').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('shows an error card with Try again and Reload page instead of a blank page', () => {
    const Boom = () => {
      throw new Error('boom: chunk failed to load')
    }

    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    )

    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(screen.getByText('boom: chunk failed to load')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /reload page/i })).toBeInTheDocument()
    // The page is not blank: the card renders inside the app shell.
    expect(document.body.textContent).toContain('Something went wrong')
  })

  it('Try again recovers when the child renders fine on the next attempt', () => {
    let fail = true
    const Flaky = () => {
      if (fail) throw new Error('first render fails')
      return <div>recovered content</div>
    }

    render(
      <ErrorBoundary>
        <Flaky />
      </ErrorBoundary>,
    )
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()

    fail = false
    fireEvent.click(screen.getByRole('button', { name: /try again/i }))

    expect(screen.getByText('recovered content')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('Reload page asks the browser for a fresh copy', () => {
    const reload = vi.fn()
    const originalLocation = window.location
    Object.defineProperty(window, 'location', {
      value: { reload },
      configurable: true,
    })
    try {
      const Boom = () => {
        throw new Error('stale chunk')
      }
      render(
        <ErrorBoundary>
          <Boom />
        </ErrorBoundary>,
      )

      fireEvent.click(screen.getByRole('button', { name: /reload page/i }))

      // A failed lazy chunk is cached as rejected by React, so Try again
      // alone rethrows the same error. Reload is the real recovery when
      // a deploy shipped new chunks while the tab was open.
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        configurable: true,
      })
    }
  })

  it('clears the error when resetKey changes (navigating away from a crashed page)', () => {
    let fail = true
    const Flaky = () => {
      if (fail) throw new Error('crashed page')
      return <div>next page</div>
    }

    const { rerender } = render(
      <ErrorBoundary resetKey="/providers">
        <Flaky />
      </ErrorBoundary>,
    )
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()

    fail = false
    rerender(
      <ErrorBoundary resetKey="/keys">
        <Flaky />
      </ErrorBoundary>,
    )

    expect(screen.getByText('next page')).toBeInTheDocument()
    expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument()
  })

  it('keeps the error while resetKey stays the same', () => {
    const Boom = () => {
      throw new Error('still broken')
    }

    const { rerender } = render(
      <ErrorBoundary resetKey="/providers">
        <Boom />
      </ErrorBoundary>,
    )
    rerender(
      <ErrorBoundary resetKey="/providers">
        <Boom />
      </ErrorBoundary>,
    )

    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
  })
})
