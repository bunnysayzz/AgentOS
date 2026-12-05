import api from './api'
import { getApiBaseUrl } from '@/utils/runtimeEnv'

export interface SsoConfig {
  enabled: boolean
  configured: boolean
  display_name: string
  issuer_url: string
}

/** Public: is SSO on, and what should the login button say? */
export async function fetchSsoConfig(): Promise<SsoConfig> {
  const { data } = await api.get<SsoConfig>('/auth/sso/config')
  return data
}

/** The URL that starts an SSO login (browser navigates there). */
export function ssoLoginUrl(next?: string | null): string {
  const base = getApiBaseUrl()
  const params = new URLSearchParams({
    frontend_origin: window.location.origin,
  })
  if (next) params.set('next', next)
  return `${base}/auth/sso/login?${params.toString()}`
}
