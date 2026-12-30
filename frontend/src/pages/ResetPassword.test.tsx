import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import ResetPassword from './ResetPassword'
import api from '@/services/api'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

function renderReset(entry: string) {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/reset-password" element={<ResetPassword />} />
        <Route path="/login" element={<div>login-marker</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('ResetPassword', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(api.post).mockResolvedValue({ data: {} } as never)
  })

  it('does not redeem on page load, only on submit', async () => {
    const user = userEvent.setup()
    renderReset('/reset-password?token=abc123')
    expect(await screen.findByLabelText('New password')).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
    await user.type(screen.getByLabelText('New password'), 'New-pass-123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'New-pass-123!')
    await user.click(screen.getByRole('button', { name: /set new password/i }))
    expect(api.post).toHaveBeenCalledWith('/auth/password-reset/redeem', {
      token: 'abc123',
      new_password: 'New-pass-123!',
    })
    expect(await screen.findByText(/password has been changed/i)).toBeInTheDocument()
  })

  it('shows the server error for a dead link', async () => {
    vi.mocked(api.post).mockRejectedValue({
      response: { data: { detail: 'That reset link is invalid, expired, or already used.' } },
    })
    const user = userEvent.setup()
    renderReset('/reset-password?token=dead')
    await user.type(await screen.findByLabelText('New password'), 'New-pass-123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'New-pass-123!')
    await user.click(screen.getByRole('button', { name: /set new password/i }))
    expect(await screen.findByText(/invalid, expired, or already used/)).toBeInTheDocument()
  })

  it('without a token it asks for a fresh link', async () => {
    renderReset('/reset-password')
    expect(await screen.findByText(/needs a reset link/)).toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
  })
})
