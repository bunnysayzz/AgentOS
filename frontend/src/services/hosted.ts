import api from '@/services/api'

/** Hosted free tier caps (#542): operator switches, global caps,
 * free plan caps and per-user overrides. Superuser only on the
 * server; no secret value ever passes through here. */
export interface HostedCaps {
  switches: Record<string, boolean>
  global_caps: Record<string, number>
  plan_caps: Record<string, number>
  user_overrides: Record<string, Record<string, number>>
  readiness?: {
    hosted_mode: boolean
    persistent_storage: boolean
    storage_backend: string
    email_sender: boolean
    turnstile: boolean
    google_signin: boolean
    signup_ready: boolean
    credits_ready: boolean
  }
  global_usage: {
    spent_usd: number
    held_reserved_usd: number
    cap_usd: number
    resets_at: string
  }
}

export async function fetchHostedCaps(): Promise<HostedCaps> {
  const { data } = await api.get('/admin/hosted-caps')
  return data
}

export async function saveHostedCaps(patch: {
  switches?: Record<string, boolean>
  global_caps?: Record<string, number>
  plan_caps?: Record<string, number>
  user_overrides?: Record<string, Record<string, number> | null>
}): Promise<HostedCaps> {
  const { data } = await api.patch('/admin/hosted-caps', patch)
  return data
}
