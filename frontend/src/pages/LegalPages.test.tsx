import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Terms from './Terms'
import Privacy from './Privacy'
import Login from './Login'

describe('Terms page', () => {
  it('renders the Terms of Service with key sections', () => {
    render(
      <MemoryRouter>
        <Terms />
      </MemoryRouter>,
    )
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Terms of Service')
    expect(screen.getByText('1. Acceptance of Terms')).toBeInTheDocument()
    expect(screen.getByText('8. Fees & Plans')).toBeInTheDocument()
    expect(screen.getByText('11. Limitation of Liability')).toBeInTheDocument()
    // All 14 sections kept
    expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(14)
    // Cross-link to privacy
    expect(screen.getByRole('link', { name: /privacy policy/i })).toBeInTheDocument()
  })

  it('uses the login card shell with the current date and a back link', () => {
    render(
      <MemoryRouter>
        <Terms />
      </MemoryRouter>,
    )
    expect(screen.getByText('Last updated: December 2026')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /back to agentos/i })).toHaveAttribute('href', '/')
    // Logo tile from the shared auth card, linking home
    expect(screen.getByRole('link', { name: /agentos studio - home/i })).toHaveAttribute('href', '/')
  })
})

describe('Privacy page', () => {
  it('renders the Privacy Policy with GDPR sections', () => {
    render(
      <MemoryRouter>
        <Privacy />
      </MemoryRouter>,
    )
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Privacy Policy')
    expect(screen.getByText('8. Your Rights (GDPR & CCPA)')).toBeInTheDocument()
    expect(screen.getByText('7. Data Retention')).toBeInTheDocument()
    // All 12 sections kept
    expect(screen.getAllByRole('heading', { level: 2 })).toHaveLength(12)
    expect(screen.getByRole('link', { name: /terms of service/i })).toBeInTheDocument()
  })

  it('tells the truth about passwords, hosting, trash and contact', () => {
    render(
      <MemoryRouter>
        <Privacy />
      </MemoryRouter>,
    )
    // Local accounts store a bcrypt hash, Firebase stores its own hash.
    expect(screen.getByText(/bcrypt hash/)).toBeInTheDocument()
    expect(screen.queryByText(/never see or store your password/i)).not.toBeInTheDocument()
    // Hosted stack and self-host alternatives are both named.
    expect(screen.getByText(/Heroku/)).toBeInTheDocument()
    expect(screen.getByText(/Firestore/)).toBeInTheDocument()
    expect(screen.getByText(/SQLite, Postgres, MySQL or MongoDB/)).toBeInTheDocument()
    // Trash retention and the real contact route, no invented email.
    expect(screen.getByText(/move to Trash and stay there, with no auto-delete/)).toBeInTheDocument()
    expect(screen.getByText(/no support email/i)).toBeInTheDocument()
    expect(screen.queryByText(/support email listed/i)).not.toBeInTheDocument()
  })

  it('uses the login card shell with the current date and a back link', () => {
    render(
      <MemoryRouter>
        <Privacy />
      </MemoryRouter>,
    )
    expect(screen.getByText('Last updated: December 2026')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /back to agentos/i })).toHaveAttribute('href', '/')
    // Logo tile from the shared auth card, linking home
    expect(screen.getByRole('link', { name: /agentos studio - home/i })).toHaveAttribute('href', '/')
  })
})

describe('Login page legal links', () => {
  it('minimalist login shows no terms or privacy links', async () => {
    render(
      <MemoryRouter>
        <Login />
      </MemoryRouter>,
    )
    // The login page shows a google-checking spinner briefly; the form
    // renders after checkGoogleRedirect calls onNoRedirect (stubbed sync).
    const signIn = await screen.findByRole('button', { name: /^sign in$/i })
    expect(signIn).toBeInTheDocument()
    // The minimalist redesign removed the terms agreement line, so the
    // login page no longer links to Terms or Privacy.
    expect(screen.queryByRole('link', { name: /^terms$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /privacy policy/i })).not.toBeInTheDocument()
  })
})
