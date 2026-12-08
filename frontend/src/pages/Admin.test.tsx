import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Admin from './Admin'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/demo', () => ({
  fetchDeploymentSettings: vi.fn(),
  saveDeploymentSettings: vi.fn(),
  exportSettings: vi.fn(),
}))

vi.mock('@/services/graphql', () => ({
  fetchStorageSettingsGraphQL: vi.fn(),
}))

import { fetchDeploymentSettings } from '@/services/demo'
import { fetchStorageSettingsGraphQL } from '@/services/graphql'

const SETTINGS: Record<string, { value: string | number | boolean; source: string; locked: boolean }> = {
  guest_enabled: { value: true, source: 'default', locked: false },
  demo_enabled: { value: true, source: 'default', locked: false },
  registration_open: { value: false, source: 'default', locked: false },
  instance_name: { value: 'AgentOS Studio', source: 'default', locked: false },
}

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderAdmin() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Admin />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Admin page', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'a', refreshToken: 'r', isAuthenticated: true,
      user: { id: 'u1', email: 'admin@example.com', username: 'admin', fullName: 'Admin', isSuperuser: true },
    })
    ;(fetchStorageSettingsGraphQL as any).mockResolvedValue({
      provider: 'local',
      endpoint_url: '',
      bucket: '',
      region: '',
      access_key_id: '',
      addressing_style: 'auto',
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

  it('renders the deployment settings outside Settings, for superusers', async () => {
    renderAdmin()
    expect(await screen.findByRole('heading', { level: 1, name: 'Admin' })).toBeInTheDocument()
    expect(await screen.findByRole('heading', { level: 2, name: 'Admin Settings' })).toBeInTheDocument()
    expect(screen.getByText('Showing 4 of 4 settings.')).toBeInTheDocument()
  })

  it('shows the Admin only panel for non-superusers', async () => {
    useAuthStore.setState({
      user: { id: 'u1', email: 'a@b.com', username: 'ab', fullName: 'Ada B', isSuperuser: false },
    })
    renderAdmin()
    expect(await screen.findByText('Admin only')).toBeInTheDocument()
    expect(screen.queryByText('Showing 4 of 4 settings.')).not.toBeInTheDocument()
  })
})
