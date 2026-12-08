import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import AuthCard from './AuthCard'

describe('AuthCard', () => {
  it('renders a minimal card with the logo and children, no heading by default', () => {
    render(
      <MemoryRouter>
        <AuthCard>
          <p>child-marker</p>
        </AuthCard>
      </MemoryRouter>,
    )
    expect(screen.getByText('child-marker')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'AgentOS Studio - home' })).toHaveAttribute('href', '/')
    expect(screen.queryByRole('heading')).not.toBeInTheDocument()
  })

  it('renders a small functional title when given one', () => {
    render(
      <MemoryRouter>
        <AuthCard title="Two-factor auth">
          <p>child-marker</p>
        </AuthCard>
      </MemoryRouter>,
    )
    expect(screen.getByText('Two-factor auth')).toBeInTheDocument()
  })
})
