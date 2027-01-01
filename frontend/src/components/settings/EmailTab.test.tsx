import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import EmailTab from './EmailTab'
import {
  copyEmailLink,
  fetchEmailSettings,
  saveEmailSettings,
  sendTestEmail,
  type EmailSettings,
} from '@/services/email'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/email', () => ({
  fetchEmailSettings: vi.fn(),
  saveEmailSettings: vi.fn(),
  sendTestEmail: vi.fn(),
  copyEmailLink: vi.fn(),
}))

const PRESETS = [
  { key: 'resend', label: 'Resend', host: 'smtp.resend.com', port: 587, tls_mode: 'starttls', username: 'resend', username_hint: 'Username is literally resend.', help: 'Verify your domain in Resend.' },
  { key: 'brevo', label: 'Brevo', host: 'smtp-relay.brevo.com', port: 587, tls_mode: 'starttls', username: '', username_hint: 'Brevo SMTP login.', help: 'Create an SMTP key.' },
  { key: 'mailgun', label: 'Mailgun', host: 'smtp.mailgun.org', port: 587, tls_mode: 'starttls', username: '', username_hint: 'postmaster@domain.', help: 'EU host exists.' },
  { key: 'ses', label: 'Amazon SES', host: 'email-smtp.us-east-1.amazonaws.com', port: 587, tls_mode: 'starttls', username: '', username_hint: 'SES SMTP credentials.', help: 'Sandbox first.' },
  { key: 'gmail', label: 'Gmail', host: 'smtp.gmail.com', port: 587, tls_mode: 'starttls', username: '', username_hint: 'Full Gmail address, app password.', help: 'App password, no DNS.' },
  { key: 'custom', label: 'Custom SMTP', host: '', port: 587, tls_mode: 'starttls', username: '', username_hint: 'Provider login.', help: 'Any SMTP server.' },
]

const OFF: EmailSettings = {
  status: 'off', configured: false, enabled: true, source: 'none',
  env_state: 'none', read_only: false, demo_suppressed: false,
  provider: 'custom', host: '', port: 587, username: '', from_name: '',
  from_address: '', tls_mode: 'starttls', public_url: '',
  password_set: false, missing: ['host', 'from address'], warnings: [],
  last_test_at: null, last_test_ok: null, last_test_error: null,
  presets: PRESETS,
}

function renderTab() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <EmailTab />
    </QueryClientProvider>,
  )
}

describe('EmailTab', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'admin@example.com', username: 'admin', fullName: 'Admin', isSuperuser: true },
    })
    vi.mocked(fetchEmailSettings).mockResolvedValue(OFF)
    vi.mocked(saveEmailSettings).mockResolvedValue({
      ...OFF, status: 'connected', configured: true, provider: 'resend',
      host: 'smtp.resend.com', username: 'resend',
      from_address: 'noreply@example.com', password_set: true, missing: [],
    })
    vi.mocked(sendTestEmail).mockResolvedValue({ ok: true, detail: 'Test email sent to admin@example.com.' })
    vi.mocked(copyEmailLink).mockResolvedValue({
      email: 'user@example.com', purpose: 'reset',
      link: '/reset-password?token=abc', expires_in: '45 minutes',
    })
  })

  it('shows the honest off state and all provider presets', async () => {
    renderTab()
    expect(await screen.findByText(/Email is off/)).toBeInTheDocument()
    expect(screen.getByText(/copy invite and reset links by hand/)).toBeInTheDocument()
    const provider = screen.getByLabelText('Provider') as HTMLSelectElement
    expect([...provider.options].map((o) => o.text)).toEqual([
      'Resend', 'Brevo', 'Mailgun', 'Amazon SES', 'Gmail', 'Custom SMTP',
    ])
  })

  it('preset fills host and username, save sends the password once', async () => {
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/Email is off/)
    await user.selectOptions(screen.getByLabelText('Provider'), 'resend')
    expect(screen.getByLabelText('SMTP host')).toHaveValue('smtp.resend.com')
    expect(screen.getByLabelText('Username')).toHaveValue('resend')
    await user.type(screen.getByLabelText('Password'), 're_secret')
    await user.type(screen.getByLabelText('From address'), 'noreply@example.com')
    await user.click(screen.getByRole('button', { name: /save email settings/i }))
    expect(saveEmailSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        provider: 'resend', host: 'smtp.resend.com', username: 'resend',
        password: 're_secret', from_address: 'noreply@example.com',
      }),
    )
  })

  it('test email shows the inline result', async () => {
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/Email is off/)
    await user.click(screen.getByRole('button', { name: /send test email/i }))
    expect(sendTestEmail).toHaveBeenCalledWith(
      'admin@example.com', expect.objectContaining({ provider: 'custom' }),
    )
    expect(await screen.findByText(/OK: Test email sent/)).toBeInTheDocument()
  })

  it('env managed form is read only', async () => {
    vi.mocked(fetchEmailSettings).mockResolvedValue({
      ...OFF, status: 'connected', configured: true, source: 'env',
      env_state: 'complete', read_only: true, provider: 'custom',
      host: 'smtp.env.example.com', from_address: 'env@example.com',
      password_set: true, missing: [],
    })
    renderTab()
    expect(await screen.findByText(/Managed by environment variables/)).toBeInTheDocument()
    expect(screen.getByLabelText('SMTP host')).toBeDisabled()
    expect(screen.getByRole('button', { name: /save email settings/i })).toBeDisabled()
  })

  it('partial env warning is shown', async () => {
    vi.mocked(fetchEmailSettings).mockResolvedValue({
      ...OFF, env_state: 'partial',
      warnings: ['Some SMTP env vars are set but the set is incomplete, so the env values are ignored.'],
    })
    renderTab()
    expect(await screen.findByText(/env values are ignored/)).toBeInTheDocument()
  })

  it('admin can copy a reset link by hand', async () => {
    const user = userEvent.setup()
    renderTab()
    await screen.findByText(/Email is off/)
    await user.type(screen.getByLabelText('Account email'), 'user@example.com')
    await user.click(screen.getByRole('button', { name: /make link/i }))
    expect(copyEmailLink).toHaveBeenCalledWith('user@example.com', 'reset')
    expect(await screen.findByText(/only shown once/)).toBeInTheDocument()
    expect(screen.getByText(/reset-password\?token=abc/)).toBeInTheDocument()
  })
it('shows the server error with retry instead of loading forever (#548)', async () => {
    vi.mocked(fetchEmailSettings).mockRejectedValue({
      response: { status: 403, data: { detail: 'Superuser privileges required' } },
    })
    renderTab()
    expect(await screen.findByText(/Superuser privileges required/)).toBeInTheDocument()
    expect(screen.queryByText(/Loading email settings/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument()
  })
})
