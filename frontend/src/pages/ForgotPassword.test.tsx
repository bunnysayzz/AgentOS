import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import ForgotPassword from './ForgotPassword'
// The central stub in src/test/setup.ts mocks '@/services/firebase' with a
// vi.fn for sendPasswordResetEmailWrapper - import and stub per-test.
import { sendPasswordResetEmailWrapper } from '@/services/firebase'
import { fetchSetupStatus } from '@/services/demo'
import api from '@/services/api'

vi.mock('@/services/demo', () => ({
  fetchSetupStatus: vi.fn(),
}))

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

function renderForgot() {
  return render(
    <MemoryRouter>
      <ForgotPassword />
    </MemoryRouter>,
  )
}

describe('ForgotPassword', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(sendPasswordResetEmailWrapper as any).mockResolvedValue(undefined)
    ;(fetchSetupStatus as any).mockResolvedValue({
      local_auth_available: false, firebase_configured: true, email_enabled: false,
    })
    ;(api.post as any).mockResolvedValue({ data: { email_enabled: true } })
  })

  it('renders the reset form', async () => {
    renderForgot()
    expect(await screen.findByRole('heading', { name: /reset your password/i })).toBeInTheDocument()
    expect(screen.getByPlaceholderText('you@example.com')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /send reset link/i })).toBeInTheDocument()
  })

  it('sends the reset email and shows the success screen', async () => {
    const user = userEvent.setup()
    renderForgot()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.click(screen.getByRole('button', { name: /send reset link/i }))

    expect(sendPasswordResetEmailWrapper).toHaveBeenCalledWith('a@b.com')
    expect(await screen.findByRole('heading', { name: /check your inbox/i })).toBeInTheDocument()
    expect(screen.getByText(/a@b\.com/)).toBeInTheDocument()
  })

  it('shows the success screen even for unknown accounts (anti-enumeration)', async () => {
    ;(sendPasswordResetEmailWrapper as any).mockRejectedValue({ code: 'auth/user-not-found' })
    const user = userEvent.setup()
    renderForgot()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'ghost@example.com')
    await user.click(screen.getByRole('button', { name: /send reset link/i }))

    // Same success screen as a real account - no "account not found" leak.
    expect(await screen.findByRole('heading', { name: /check your inbox/i })).toBeInTheDocument()
    expect(screen.queryByText(/not found/i)).not.toBeInTheDocument()
  })

  it('shows an error for an invalid email address', async () => {
    // Syntactically valid address so the form's native email validation
    // passes and the (mocked) Firebase auth/invalid-email rejection is what
    // the page surfaces.
    ;(sendPasswordResetEmailWrapper as any).mockRejectedValue({ code: 'auth/invalid-email' })
    const user = userEvent.setup()
    renderForgot()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'bad@example.com')
    await user.click(screen.getByRole('button', { name: /send reset link/i }))

    expect(await screen.findByText('Please enter a valid email address.')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: /check your inbox/i })).not.toBeInTheDocument()
  })

  it('resends from the success screen', async () => {
    const user = userEvent.setup()
    renderForgot()

    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.click(screen.getByRole('button', { name: /send reset link/i }))
    await screen.findByRole('heading', { name: /check your inbox/i })

    await user.click(screen.getByRole('button', { name: /resend email/i }))

    expect(sendPasswordResetEmailWrapper).toHaveBeenCalledTimes(2)
  })

  it('local account with email on resets through this server', async () => {
    ;(fetchSetupStatus as any).mockResolvedValue({
      local_auth_available: true, firebase_configured: false, email_enabled: true,
    })
    const user = userEvent.setup()
    renderForgot()
    await user.type(await screen.findByPlaceholderText('you@example.com'), 'a@b.com')
    await user.click(screen.getByRole('button', { name: /send reset link/i }))
    expect(api.post).toHaveBeenCalledWith('/auth/password-reset/request', { email: 'a@b.com' })
    expect(sendPasswordResetEmailWrapper).not.toHaveBeenCalled()
    expect(await screen.findByRole('heading', { name: /check your inbox/i })).toBeInTheDocument()
  })

  it('local account with email off gets the honest admin copy message', async () => {
    ;(fetchSetupStatus as any).mockResolvedValue({
      local_auth_available: true, firebase_configured: false, email_enabled: false,
    })
    renderForgot()
    expect(
      await screen.findByText(/not set up on this server/),
    ).toBeInTheDocument()
    expect(screen.getByText(/copy a reset link/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /send reset link/i })).not.toBeInTheDocument()
  })
})
