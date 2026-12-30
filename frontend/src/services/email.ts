import api from '@/services/api'

/** Dynamic email settings (Settings, Email, admin only).
 * The password is write only: the API only says whether one is set. */
export interface EmailPreset {
  key: string
  label: string
  host: string
  port: number
  tls_mode: string
  username: string
  username_hint: string
  help: string
}

export interface EmailSettings {
  status: 'connected' | 'off' | 'incomplete' | 'demo_disabled'
  configured: boolean
  enabled: boolean
  source: 'env' | 'saved' | 'none'
  env_state: 'complete' | 'partial' | 'none'
  read_only: boolean
  demo_suppressed: boolean
  provider: string
  host: string
  port: number
  username: string
  from_name: string
  from_address: string
  tls_mode: string
  public_url: string
  password_set: boolean
  missing: string[]
  warnings: string[]
  last_test_at: string | null
  last_test_ok: boolean | null
  last_test_error: string | null
  presets: EmailPreset[]
}

export interface EmailSettingsUpdate {
  provider?: string
  host?: string
  port?: number
  username?: string
  password?: string
  clear_password?: boolean
  from_name?: string
  from_address?: string
  tls_mode?: string
  public_url?: string
  enabled?: boolean
}

export async function fetchEmailSettings(): Promise<EmailSettings> {
  const { data } = await api.get('/admin/settings/email')
  return data
}

export async function saveEmailSettings(
  updates: EmailSettingsUpdate,
): Promise<EmailSettings> {
  const { data } = await api.patch('/admin/settings/email', updates)
  return data.settings
}

export async function sendTestEmail(
  to: string,
  form: EmailSettingsUpdate,
): Promise<{ ok: boolean; detail: string; suppressed?: boolean }> {
  const { data } = await api.post('/admin/settings/email/test', { to, ...form })
  return data
}

export async function copyEmailLink(
  email: string,
  purpose: 'verify' | 'reset',
): Promise<{ email: string; purpose: string; link: string; expires_in: string }> {
  const { data } = await api.post('/admin/email/copy-link', { email, purpose })
  return data
}
