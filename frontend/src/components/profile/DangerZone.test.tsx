import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import DangerZone from './DangerZone'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/firebase', () => ({
  firebaseHasPasswordProvider: () => true,
  reauthenticateForSensitiveAction: vi.fn().mockResolvedValue('fresh-firebase-token'),
}))

import api from '@/services/api'

const STATUS = {
  email: 'a@b.com',
  methods: { local_password: false, totp: false, email_code: false, firebase: true },
  deletion: null,
}

describe('DangerZone account security', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/users/me/security-status') return Promise.resolve({ data: STATUS })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url === '/users/me/reauth/verify') {
        return Promise.resolve({ data: { reauth_token: 'reauth-1' } })
      }
      if (url === '/users/me/delete/schedule') {
        return Promise.resolve({
          data: { scheduled: true, execute_after: '2026-12-23T00:00:00Z' },
        })
      }
      return Promise.resolve({ data: {} })
    })
  })

  it('delete is multi-step and the final button needs typed DELETE plus email', async () => {
    const user = userEvent.setup()
    render(<DangerZone accountId="u1" email="a@b.com" />)
    await user.click(await screen.findByRole('button', { name: /delete account/i }))
    expect(screen.getByText(/step 1 of 4/i)).toBeInTheDocument()
    expect(screen.getByText(/7-day grace period/i)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /i understand, continue/i }))
    // Reauth step: password required before continuing.
    expect(screen.getByText(/step 2 of 4/i)).toBeInTheDocument()
    const confirm = screen.getByRole('button', { name: /confirm it is me/i })
    expect(confirm).toBeDisabled()
    await user.type(screen.getByPlaceholderText(/enter your password/i), 'hunter2hunter2')
    expect(confirm).toBeEnabled()
    await user.click(confirm)
    // Typed confirmation step gates the schedule button.
    expect(await screen.findByText(/step 3 of 4/i)).toBeInTheDocument()
    const schedule = screen.getByRole('button', { name: /schedule deletion/i })
    expect(schedule).toBeDisabled()
    await user.type(screen.getByPlaceholderText('DELETE'), 'DELETE')
    expect(schedule).toBeDisabled()
    await user.type(screen.getByPlaceholderText('a@b.com'), 'a@b.com')
    expect(schedule).toBeEnabled()
    await user.click(schedule)
    expect(await screen.findByText(/step 4 of 4/i)).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/users/me/delete/schedule',
      expect.objectContaining({ confirm_text: 'DELETE', confirm_email: 'a@b.com' }),
    )
  })

  it('export asks for reauth first, no one-click download', async () => {
    const user = userEvent.setup()
    render(<DangerZone accountId="u1" email="a@b.com" />)
    await user.click(await screen.findByRole('button', { name: /export data/i }))
    expect(screen.getByText(/works once and expires in 5 minutes/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /confirm it is me/i })).toBeDisabled()
  })

  it('scheduled deletion shows a cancel banner', async () => {
    ;(api.get as any).mockResolvedValue({
      data: {
        ...STATUS,
        deletion: {
          scheduled_at: '2026-12-16T00:00:00Z',
          execute_after: '2026-12-23T00:00:00Z',
          grace_days: 7,
        },
      },
    })
    render(<DangerZone accountId="u1" email="a@b.com" />)
    expect(await screen.findByText(/account deletion is scheduled/i)).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: /cancel deletion, keep my account/i }),
    ).toBeInTheDocument()
  })
})
