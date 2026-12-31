import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Settings from './Settings'
import ConfirmDialog from '@/components/ConfirmDialog'
import ToastContainer from '@/components/Toast'
import { useAuthStore } from '@/stores/authStore'
import api from '@/services/api'

vi.mock('@/services/demo', () => ({
  fetchDeploymentSettings: vi.fn(),
  saveDeploymentSettings: vi.fn(),
  exportSettings: vi.fn(),
  fetchSetupStatus: vi.fn().mockResolvedValue({ password_min_length: 8 }),
}))

vi.mock('@/services/storage', () => ({
  fetchStorageSettings: vi.fn().mockResolvedValue({
    provider: 'local',
    endpoint_url: '',
    bucket: '',
    region: '',
    access_key_id: '',
    addressing_style: 'auto',
    key_prefix: '',
    sources: {},
    locked: {},
    secret_configured: false,
  }),
  saveStorageSettings: vi.fn(),
  testStorageConnection: vi.fn(),
}))

import { fetchDeploymentSettings } from '@/services/demo'

const SETTINGS: Record<string, { value: string | number | boolean; source: string; locked: boolean }> = {
  guest_enabled: { value: true, source: 'default', locked: false },
  demo_enabled: { value: true, source: 'default', locked: false },
  registration_open: { value: false, source: 'default', locked: false },
  gallery_public: { value: true, source: 'default', locked: false },
  default_provider: { value: 'openai', source: 'default', locked: false },
  default_model: { value: 'gpt-4o', source: 'default', locked: false },
  demo_budget_monthly_usd: { value: 25, source: 'default', locked: false },
  demo_budget_daily_usd: { value: 5, source: 'default', locked: false },
  guest_chat_per_minute: { value: 5, source: 'default', locked: false },
  guest_chat_per_hour: { value: 20, source: 'default', locked: false },
  password_min_length: { value: 8, source: 'default', locked: false },
  session_timeout_hours: { value: 24, source: 'default', locked: false },
  max_sessions_per_user: { value: 5, source: 'default', locked: false },
  allow_user_provider_keys: { value: false, source: 'default', locked: false },
  artifact_max_size_mb: { value: 10, source: 'default', locked: false },
  telemetry_retention_days: { value: 90, source: 'default', locked: false },
  audit_retention_days: { value: 90, source: 'default', locked: false },
  instance_name: { value: 'AgentOS Studio', source: 'default', locked: false },
  instance_tagline: { value: '', source: 'default', locked: false },
  demo_reset_enabled: { value: true, source: 'default', locked: false },
  sso_enabled: { value: false, source: 'default', locked: false },
  sso_issuer_url: { value: '', source: 'default', locked: false },
  sso_client_id: { value: '', source: 'default', locked: false },
  sso_scopes: { value: 'openid email profile', source: 'default', locked: false },
  sso_display_name: { value: 'SSO', source: 'default', locked: false },
  require_2fa: { value: false, source: 'default', locked: false },
  otel_enabled: { value: false, source: 'default', locked: false },
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const PROFILE = {
  id: 'u1',
  email: 'a@b.com',
  username: 'ab',
  full_name: 'Ada B',
  avatar_url: null,
  is_active: true,
  is_superuser: false,
  is_verified: true,
  last_login_at: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: null,
}

function renderSettings(initialEntry = '/settings') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <QueryClientProvider client={queryClient}>
        <Settings />
        <ConfirmDialog />
        <ToastContainer />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Settings - one surface, tabbed', () => {
  beforeEach(() => {
    localStorage.clear()
    useAuthStore.setState({
      accessToken: 'tok',
      refreshToken: '',
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'ab', fullName: 'Ada B', avatarUrl: undefined, isSuperuser: false },
    })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/users/me') return Promise.resolve({ data: PROFILE })
      if (url === '/mcp/tools') {
        return Promise.resolve({
          data: [
            { name: 'list_workspaces', description: 'List workspaces' },
            { name: 'run_agent', description: 'Run an agent' },
          ],
        })
      }
      if (url === '/mcp/models') {
        return Promise.resolve({
          data: { models: [{ id: 'openai/gpt-4o', provider: 'openai', model_name: 'gpt-4o', is_active: true }], total: 1 },
        })
      }
      if (url === '/mcp/servers') return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    ;(fetchDeploymentSettings as any).mockResolvedValue({
      settings: SETTINGS,
      mode: 'shared',
      mode_source: 'default',
      auth_mode: 'firebase',
      storage_backend: 'firestore',
      admin_email: 'admin@example.com',
      persistent_config: true,
      audit: [],
    })
  })

  it('defaults to the Profile tab with the profile form and Danger Zone', async () => {
    renderSettings()
    expect(await screen.findByRole('tab', { name: 'Profile' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Profile' })).toHaveAttribute('aria-selected', 'true')
    expect(await screen.findByText('Danger Zone')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /export data/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /delete account/i })).toBeInTheDocument()
  })

  it('shows password and 2FA on the Security tab', async () => {
    renderSettings('/settings?tab=security')
    expect(await screen.findByText('Two-factor authentication')).toBeInTheDocument()
    expect(screen.getByText(/current password/i)).toBeInTheDocument()
  })

  it('shows the API keys list and the live guide on the API Keys tab', async () => {
    renderSettings('/settings?tab=api-keys')
    expect(await screen.findByText('Connect an AI agent')).toBeInTheDocument()
    expect(await screen.findByText('list_workspaces')).toBeInTheDocument()
    expect(screen.getByText('run_agent')).toBeInTheDocument()
  })

  it('hides the Admin tab for non-superusers and falls back to Profile', async () => {
    renderSettings('/settings?tab=admin')
    expect(await screen.findByText('Danger Zone')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Admin' })).not.toBeInTheDocument()
    expect(screen.getByTestId('settings-tab-notice')).toBeInTheDocument()
  })

  it('has no Admin tab for superusers either - Admin lives on its own page now', async () => {
    useAuthStore.setState({
      user: { id: 'u1', email: 'a@b.com', username: 'ab', fullName: 'Ada B', avatarUrl: undefined, isSuperuser: true },
    })
    renderSettings('/settings?tab=admin')
    expect(await screen.findByText('Danger Zone')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Admin' })).not.toBeInTheDocument()
  })

  it('falls back to Profile for an unknown tab, with a notice, never silently (#531)', async () => {
    renderSettings('/settings?tab=nope')
    expect(await screen.findByText('Danger Zone')).toBeInTheDocument()
    expect(screen.getByTestId('settings-tab-notice')).toHaveTextContent(
      'The "nope" settings tab is not available for your account, so Profile is shown instead.',
    )
  })

  it('shows the Email tab for a signed-in non-superuser (#531)', async () => {
    // The default fixture user is not a superuser: the tab used to
    // be superuser-gated, so it vanished on live for the owner.
    renderSettings()
    expect(await screen.findByRole('tab', { name: 'Email' })).toBeInTheDocument()
    expect(screen.queryByTestId('settings-tab-notice')).not.toBeInTheDocument()
  })

  it('hides the Email tab for guests and says so on a deep link (#531)', async () => {
    useAuthStore.setState({ accessToken: '', isAuthenticated: false, user: null })
    renderSettings('/settings?tab=email')
    expect(await screen.findByTestId('settings-tab-notice')).toHaveTextContent(
      'The "email" settings tab is not available for your account, so Profile is shown instead.',
    )
    expect(screen.queryByRole('tab', { name: 'Email' })).not.toBeInTheDocument()
  })

  it('switching tabs changes the panel', async () => {
    const user = userEvent.setup()
    renderSettings()
    await screen.findByText('Danger Zone')
    await user.click(screen.getByRole('tab', { name: 'Security' }))
    expect(await screen.findByText('Two-factor authentication')).toBeInTheDocument()
    expect(screen.queryByText('Danger Zone')).not.toBeInTheDocument()
  })
})
