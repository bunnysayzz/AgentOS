import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GuestBanner from './GuestBanner'
import { GUEST_BANNER_TEXT } from '@/utils/guest'

describe('GuestBanner', () => {
  it('shows the guest read-only copy with Sign up / Log in CTAs', () => {
    render(
      <MemoryRouter>
        <GuestBanner />
      </MemoryRouter>,
    )
    expect(screen.getByRole('status')).toHaveTextContent(GUEST_BANNER_TEXT)
    expect(screen.getByRole('link', { name: 'Sign up' })).toHaveAttribute('href', '/register')
    expect(screen.getByRole('link', { name: 'Log in' })).toHaveAttribute('href', '/login')
  })
})
