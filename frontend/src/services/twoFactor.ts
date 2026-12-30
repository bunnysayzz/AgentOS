import api from './api'

export interface TwoFactorStatus {
  enabled: boolean
  enrolled: boolean
  backup_codes_remaining: number
  required_by_policy: boolean
}

export interface TwoFactorSetup {
  secret: string
  otpauth_url: string
  qr_svg_data_uri: string
}

export interface SessionUser {
  id: string
  email: string
  username: string
  full_name: string | null
  avatar_url: string | null
  is_superuser: boolean
  is_verified?: boolean
}

export interface TwoFactorVerifyResult {
  backup_codes: string[]
  access_token?: string
  refresh_token?: string
  user?: SessionUser
}

export async function fetchTwoFactorStatus(): Promise<TwoFactorStatus> {
  const { data } = await api.get<TwoFactorStatus>('/auth/2fa/status')
  return data
}

/** Start setup: returns the secret, otpauth URL and QR code (show once). */
export async function startTwoFactorSetup(challengeToken?: string): Promise<TwoFactorSetup> {
  const { data } = await api.post<TwoFactorSetup>('/auth/2fa/setup', {
    challenge_token: challengeToken ?? null,
  })
  return data
}

export async function verifyTwoFactorSetup(
  code: string,
  challengeToken?: string,
): Promise<TwoFactorVerifyResult> {
  const { data } = await api.post<TwoFactorVerifyResult>('/auth/2fa/verify-setup', {
    code,
    challenge_token: challengeToken ?? null,
  })
  return data
}

export async function disableTwoFactor(code: string): Promise<void> {
  await api.post('/auth/2fa/disable', { code })
}

export async function regenerateBackupCodes(code: string): Promise<string[]> {
  const { data } = await api.post<{ backup_codes: string[] }>('/auth/2fa/backup-codes/regenerate', { code })
  return data.backup_codes
}

/** Second step of login: trade a challenge token + code for a session. */
export async function submitTwoFactorChallenge(
  challengeToken: string,
  code: string,
): Promise<{ access_token: string; refresh_token: string; user: SessionUser }> {
  const { data } = await api.post<{ access_token: string; refresh_token: string; user: SessionUser }>('/auth/2fa/challenge', {
    challenge_token: challengeToken,
    code,
  })
  return data
}
