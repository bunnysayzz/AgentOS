import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import TwoFactorSetup from './TwoFactorSetup'

vi.mock('@/services/twoFactor', () => ({
  startTwoFactorSetup: vi.fn(),
  verifyTwoFactorSetup: vi.fn(),
}))

import { startTwoFactorSetup, verifyTwoFactorSetup } from '@/services/twoFactor'

const SETUP = {
  secret: 'JBSWY3DPEHPK3PXP',
  otpauth_url: 'otpauth://totp/AgentOS%20Studio:user@example.com?secret=JBSWY3DPEHPK3PXP&issuer=AgentOS%20Studio',
  qr_svg_data_uri: 'data:image/svg+xml;charset=utf-8,%3Csvg%3E',
}

describe('TwoFactorSetup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(startTwoFactorSetup as any).mockResolvedValue(SETUP)
    ;(verifyTwoFactorSetup as any).mockResolvedValue({ backup_codes: ['aaaa111111', 'bbbb222222'] })
  })

  it('shows the QR code and secret, then backup codes after verify', async () => {
    const user = userEvent.setup()
    render(<TwoFactorSetup />)

    expect(await screen.findByAltText('QR code to scan with your authenticator app')).toBeInTheDocument()
    expect(screen.getByText('JBSWY3DPEHPK3PXP')).toBeInTheDocument()

    await user.type(screen.getByLabelText('6-digit code from your authenticator app'), '123456')
    await user.click(screen.getByRole('button', { name: 'Verify and turn on' }))

    await waitFor(() => expect(screen.getByText('Two-factor authentication is on')).toBeInTheDocument())
    expect(screen.getByText('aaaa111111')).toBeInTheDocument()
    expect(screen.getByText('bbbb222222')).toBeInTheDocument()
    expect(verifyTwoFactorSetup).toHaveBeenCalledWith('123456', undefined)
  })

  it('shows an error when the code is wrong and stays on setup', async () => {
    const user = userEvent.setup()
    ;(verifyTwoFactorSetup as any).mockRejectedValueOnce({
      response: { data: { detail: 'That code is not right. Check the authenticator and try again.' } },
    })
    render(<TwoFactorSetup />)

    await user.type(await screen.findByLabelText('6-digit code from your authenticator app'), '000000')
    await user.click(screen.getByRole('button', { name: 'Verify and turn on' }))

    expect(await screen.findByTestId('twofa-error')).toBeInTheDocument()
    expect(screen.queryByText('Two-factor authentication is on')).toBeNull()
  })

  it('accepts only digits in the code field', async () => {
    render(<TwoFactorSetup />)
    const input = await screen.findByLabelText('6-digit code from your authenticator app')
    fireEvent.change(input, { target: { value: '12ab34cd' } })
    expect(input).toHaveValue('1234')
  })
})
