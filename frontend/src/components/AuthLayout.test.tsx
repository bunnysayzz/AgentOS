import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import AuthLayout from './AuthLayout'

describe('AuthLayout brand link', () => {
  it('links the logo home', () => {
    render(
      <MemoryRouter>
        <AuthLayout eyebrow="AgentOS Studio" title="Sign in" subtitle="Welcome back">
          <p>form</p>
        </AuthLayout>
      </MemoryRouter>,
    )
    expect(screen.getByRole('link', { name: 'AgentOS Studio - home' })).toHaveAttribute('href', '/')
  })
})
