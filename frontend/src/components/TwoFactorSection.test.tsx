import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import TwoFactorSection from './TwoFactorSection'

vi.mock('@/services/twoFactor', () => ({
  fetchTwoFactorStatus: vi.fn(),
  startTwoFactorSetup: vi.fn(),
  verifyTwoFactorSetup: vi.fn(),
  disableTwoFactor: vi.fn(),
  regenerateBackupCodes: vi.fn(),
}))

import { fetchTwoFactorStatus, regenerateBackupCodes } from '@/services/twoFactor'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

function renderSection() {
  return render(
    <QueryClientProvider client={queryClient}>
      <TwoFactorSection />
    </QueryClientProvider>,
  )
}

describe('TwoFactorSection', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
  })

  it('shows the setup button when 2FA is off', async () => {
    ;(fetchTwoFactorStatus as any).mockResolvedValue({
      enabled: false, enrolled: false, backup_codes_remaining: 0, required_by_policy: false,
    })
    renderSection()
    expect(await screen.findByText('Two-factor authentication')).toBeVisible()
    expect(screen.getByText('Off')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Set up two-factor auth' })).toBeVisible()
  })

  it('shows On, remaining codes and the regenerate button when 2FA is on', async () => {
    ;(fetchTwoFactorStatus as any).mockResolvedValue({
      enabled: true, enrolled: true, backup_codes_remaining: 7, required_by_policy: false,
    })
    ;(regenerateBackupCodes as any).mockResolvedValue(['newcode1111', 'newcode2222'])
    const user = userEvent.setup()
    renderSection()
    expect(await screen.findByText('On')).toBeVisible()
    expect(screen.getByText(/7 backup codes left/)).toBeVisible()
    await user.click(screen.getByRole('button', { name: 'New backup codes' }))
    await user.type(screen.getByLabelText(/current code/i), '123456')
    await user.click(screen.getByRole('button', { name: 'Make new codes' }))
    await waitFor(() => expect(screen.getByText('newcode1111')).toBeInTheDocument())
    expect(screen.getByText('newcode2222')).toBeInTheDocument()
  })

  it('says plainly when the instance requires 2FA', async () => {
    ;(fetchTwoFactorStatus as any).mockResolvedValue({
      enabled: false, enrolled: false, backup_codes_remaining: 0, required_by_policy: true,
    })
    renderSection()
    expect(await screen.findByText('Required by this instance')).toBeVisible()
    expect(screen.getByText(/This instance requires two-factor auth/)).toBeVisible()
  })
})
