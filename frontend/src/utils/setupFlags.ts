import type { SetupStatus } from '@/services/demo'

export const DEFAULT_INSTANCE_NAME = 'AgentOS Studio'
export const DEFAULT_PASSWORD_MIN_LENGTH = 8

/** Minimum password length the instance enforces at registration and on
 * password change. Firebase still enforces its own 6-char floor, so the
 * effective minimum is never below 6. */
export function passwordMinLength(status?: SetupStatus | null): number {
  const configured = status?.password_min_length
  const value = typeof configured === 'number' && configured > 0 ? configured : DEFAULT_PASSWORD_MIN_LENGTH
  return Math.max(6, value)
}

/** Instance name from setup status, falling back to the default brand. */
export function instanceName(status?: SetupStatus | null): string {
  const name = (status?.instance_name || '').trim()
  return name || DEFAULT_INSTANCE_NAME
}

/** Eyebrow line for the auth pages: name plus tagline when one is set. */
export function instanceEyebrow(status?: SetupStatus | null, fallback = 'agent orchestration'): string {
  const tagline = (status?.instance_tagline || '').trim()
  return `${instanceName(status)} | ${tagline || fallback}`
}
