import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import AboutTab from './AboutTab'
import UpdateBanner from '@/components/UpdateBanner'
import { useAuthStore } from '@/stores/authStore'
import type { UpdateCheck } from '@/services/updateCheck'

vi.mock('@/services/updateCheck', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/updateCheck')>()
  return { ...actual, fetchUpdateCheck: vi.fn(), fetchInstanceVersion: vi.fn() }
})

import { fetchInstanceVersion, fetchUpdateCheck } from '@/services/updateCheck'

const BASE: UpdateCheck = {
  current_version: '0.4.15',
  latest_version: '0.4.15',
  update_available: false,
  security: false,
  release_url: 'https://github.com/bunnysayzz/AgentOS/releases/tag/v0.4.15',
  published_at: '2026-12-16T00:00:00Z',
  changelog_excerpt: 'Bug fixes.',
  checked_at: '2026-12-16T06:00:00Z',
  cached: false,
  check_failed: false,
  enabled: true,
  status: 'up_to_date',
}

function renderWith(ui: React.ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  )
}

function setUser(isSuperuser: boolean) {
  useAuthStore.setState({
    accessToken: 'tok',
    isAuthenticated: true,
    user: {
      id: 'u1',
      email: 'a@b.com',
      username: 'ab',
      fullName: 'Ada B',
      avatarUrl: undefined,
      isSuperuser,
    },
  })
}

describe('About tab update status', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    ;(fetchInstanceVersion as any).mockResolvedValue('0.4.15')
    setUser(true)
  })

  it('shows current version and up to date', async () => {
    ;(fetchUpdateCheck as any).mockResolvedValue(BASE)
    renderWith(<AboutTab />)
    expect(await screen.findByText(/You are up to date/)).toBeInTheDocument()
    expect(screen.getAllByText('v0.4.15').length).toBeGreaterThan(0)
    expect(screen.getByText(/Back up before you upgrade/)).toBeInTheDocument()
    expect(screen.getByText(/docker compose pull/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /update now|auto-update/i })).not.toBeInTheDocument()
  })

  it('shows update available with security badge and changelog link', async () => {
    ;(fetchUpdateCheck as any).mockResolvedValue({
      ...BASE,
      latest_version: '0.5.0',
      update_available: true,
      security: true,
      status: 'update_available',
      changelog_excerpt: 'Security fix for auth.',
      release_url: 'https://github.com/bunnysayzz/AgentOS/releases/tag/v0.5.0',
    })
    renderWith(<AboutTab />)
    expect(await screen.findByText(/Update available:/)).toBeInTheDocument()
    expect(screen.getByText(/Security release, upgrade soon/)).toBeInTheDocument()
    expect(screen.getByText('Security fix for auth.')).toBeInTheDocument()
    expect(
      screen.getByRole('link', { name: /full release notes/i }),
    ).toHaveAttribute(
      'href',
      'https://github.com/bunnysayzz/AgentOS/releases/tag/v0.5.0',
    )
  })

  it('shows check failed without breaking, still shows version', async () => {
    ;(fetchUpdateCheck as any).mockResolvedValue({
      ...BASE,
      latest_version: null,
      check_failed: true,
      status: 'check_failed',
      changelog_excerpt: '',
    })
    renderWith(<AboutTab />)
    expect(await screen.findByText(/Could not check for updates/)).toBeInTheDocument()
    expect(screen.getByText('v0.4.15')).toBeInTheDocument()
    expect(screen.getByText('Not checked')).toBeInTheDocument()
  })

  it('shows disabled state for offline installs', async () => {
    ;(fetchUpdateCheck as any).mockResolvedValue({
      ...BASE,
      latest_version: null,
      enabled: false,
      status: 'disabled',
    })
    renderWith(<AboutTab />)
    expect(await screen.findByText(/Update checks are turned off/)).toBeInTheDocument()
  })

  it('non-admin gets a plain explanation, not an error dump', async () => {
    setUser(false)
    ;(fetchUpdateCheck as any).mockRejectedValue({ response: { status: 403 } })
    renderWith(<AboutTab />)
    expect(await screen.findByText(/Update checks are admin only/)).toBeInTheDocument()
    // The version itself is public (#432): /health carries it, so a
    // non-admin still sees which version this instance runs. Update
    // status stays admin only, and there is no check-again button.
    expect(await screen.findByText('Current version')).toBeInTheDocument()
    expect(screen.getByText('v0.4.15')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /check again/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/latest release/i)).not.toBeInTheDocument()
  })
})

describe('Update banner', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
  })

  const UPDATE: UpdateCheck = {
    ...BASE,
    latest_version: '0.5.0',
    update_available: true,
    status: 'update_available',
  }

  it('shows for superusers and dismisses per version', async () => {
    setUser(true)
    ;(fetchUpdateCheck as any).mockResolvedValue(UPDATE)
    renderWith(<UpdateBanner />)
    expect(await screen.findByText(/Update available: AgentOS v0.5.0/)).toBeInTheDocument()
    fireEvent.click(
      screen.getByRole('button', { name: /Dismiss update notice for v0.5.0/ }),
    )
    await waitFor(() =>
      expect(screen.queryByText(/Update available: AgentOS/)).not.toBeInTheDocument(),
    )
    expect(localStorage.getItem('agentos-update-dismissed-0.5.0')).toBe('1')
  })

  it('security update uses the urgent wording', async () => {
    setUser(true)
    ;(fetchUpdateCheck as any).mockResolvedValue({ ...UPDATE, security: true })
    renderWith(<UpdateBanner />)
    expect(
      await screen.findByText(/Security update available: AgentOS v0.5.0/),
    ).toBeInTheDocument()
  })

  it('never shows or fetches for non-superusers', async () => {
    setUser(false)
    ;(fetchUpdateCheck as any).mockResolvedValue(UPDATE)
    renderWith(<UpdateBanner />)
    await waitFor(() => expect(fetchUpdateCheck).not.toHaveBeenCalled())
    expect(screen.queryByText(/Update available/)).not.toBeInTheDocument()
  })
})

describe('About tab phone width (#378)', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    ;(fetchInstanceVersion as any).mockResolvedValue('0.4.15')
    setUser(true)
  })

  it('long env var names break instead of overflowing when checks are disabled', async () => {
    ;(fetchUpdateCheck as any).mockResolvedValue({ ...BASE, status: 'disabled', enabled: false })
    renderWith(<AboutTab />)
    const code = await screen.findByText('AGENTOS_UPDATE_CHECK_ENABLED=false')
    expect(code.className).toContain('break-all')
    const checkAgain = screen.getByRole('button', { name: /Check again/ })
    expect(checkAgain.parentElement?.className).toContain('flex-wrap')
  })
})
