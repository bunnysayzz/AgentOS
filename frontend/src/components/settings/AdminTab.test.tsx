import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AdminTab from './AdminTab'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/demo', () => ({
  fetchDeploymentSettings: vi.fn(),
  saveDeploymentSettings: vi.fn(),
  exportSettings: vi.fn(),
}))

vi.mock('@/services/graphql', () => ({
  fetchStorageSettingsGraphQL: vi.fn(),
}))

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(async () => ({
      data: {
        encryption_key_fingerprint: 'abc123',
        last_backup_at: null,
        last_backup_rows: null,
        key_recovery: 'keep the key separate',
      },
    })),
    post: vi.fn(async () => ({ data: {} })),
  },
}))

import { fetchDeploymentSettings } from '@/services/demo'
import { fetchStorageSettingsGraphQL } from '@/services/graphql'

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

function renderSettings() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <AdminTab />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('AdminSettings flagship page', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'a', refreshToken: 'r', isAuthenticated: true,
      user: { id: 'u1', email: 'admin@example.com', username: 'admin', fullName: 'Admin', isSuperuser: true },
    })
    ;(fetchStorageSettingsGraphQL as any).mockResolvedValue({
      provider: 'firestore',
      endpoint_url: '',
      bucket: '',
      region: '',
      access_key_id: '',
      addressing_style: 'path',
      key_prefix: '',
      secret_configured: false,
      secret_source: 'none',
      sources: {},
      locked: {},
    })
    ;(fetchDeploymentSettings as any).mockResolvedValue({
      mode: 'shared', mode_source: 'default', mode_change_note: '',
      auth_mode: 'first-admin', storage_backend: 'firestore',
      persistent_config: true, setup_completed: true, admin_email: 'admin@example.com',
      settings: SETTINGS, audit: [],
    })
  })

  it('renders all 27 settings with a Live badge each', async () => {
    renderSettings()
    await waitFor(() => expect(screen.getByText('Minimum password length')).toBeVisible())
    expect(screen.getByText('Showing 27 of 27 settings.')).toBeVisible()
    // 27 settings plus the SSO & 2FA section badge below them, plus the
    // object-storage section badge: the storage settings now load in
    // this test (mocked GraphQL fetcher), where the old REST fetch
    // failed silently and the section never rendered its badge.
    expect(screen.getAllByText('Live')).toHaveLength(29)
    expect(screen.getByRole('heading', { name: 'General' })).toBeVisible()
    expect(screen.getByRole('heading', { name: 'Auth & access' })).toBeVisible()
    expect(screen.getByRole('heading', { name: 'Single sign-on' })).toBeVisible()
    expect(screen.getByRole('heading', { name: /Single sign-on & two-factor auth/ })).toBeVisible()
    expect(screen.getByText('Require two-factor auth')).toBeVisible()
  })

  it('search filters settings and hides empty sections', async () => {
    renderSettings()
    await waitFor(() => expect(screen.getByText('Minimum password length')).toBeVisible())
    fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'password' } })
    expect(screen.getByText('Minimum password length')).toBeVisible()
    expect(screen.queryByText('Demo mode')).toBeNull()
    expect(screen.queryByText('Default provider')).toBeNull()
    expect(screen.getByText('Showing 1 of 27 settings for "password".')).toBeVisible()
  })

  it('section chips filter to one section, and a miss shows the empty state', async () => {
    renderSettings()
    await waitFor(() => expect(screen.getByText('Minimum password length')).toBeVisible())
    fireEvent.click(screen.getByRole('button', { name: 'Retention' }))
    expect(screen.getByText('Telemetry retention (days)')).toBeVisible()
    expect(screen.queryByText('Minimum password length')).toBeNull()
    expect(screen.getByText('Showing 2 of 27 settings in Retention.')).toBeVisible()

    fireEvent.click(screen.getByRole('button', { name: 'All' }))
    fireEvent.change(screen.getByLabelText('Search settings'), { target: { value: 'zzz-no-match' } })
    expect(screen.getByText('No settings match')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: 'Clear search and filters' }))
    expect(screen.getByText('Showing 27 of 27 settings.')).toBeVisible()
  })

  it('toggles a bool setting and marks the form dirty', async () => {
    renderSettings()
    await waitFor(() => expect(screen.getByText('Minimum password length')).toBeVisible())
    const toggle = screen.getByRole('switch', { name: 'Demo mode' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText('Unsaved changes - apply immediately, no restart.')).toBeVisible()
  })

  it('shows a source badge only when a field is locked by env or file', async () => {
    ;(fetchDeploymentSettings as any).mockResolvedValue({
      mode: 'shared', mode_source: 'default', mode_change_note: '',
      auth_mode: 'first-admin', storage_backend: 'firestore',
      persistent_config: true, setup_completed: true, admin_email: 'admin@example.com',
      settings: {
        ...SETTINGS,
        guest_enabled: { value: true, source: 'env', locked: true },
        demo_enabled: { value: true, source: 'file', locked: true },
      },
      audit: [],
    })
    renderSettings()
    await waitFor(() => expect(screen.getByText('Minimum password length')).toBeVisible())
    // Only the env/file-locked fields carry a source badge now.
    expect(screen.getByText('env')).toBeVisible()
    expect(screen.getByText('file')).toBeVisible()
    expect(screen.queryByText('default')).not.toBeInTheDocument()
    expect(screen.queryByText('saved')).not.toBeInTheDocument()
  })
})
