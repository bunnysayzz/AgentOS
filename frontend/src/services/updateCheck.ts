import api from '@/services/api'
import { getApiBaseUrl } from '@/utils/runtimeEnv'

/** Update status from GET /admin/update-check (superuser only).
 * The backend only notifies: it compares this instance's version with
 * the latest GitHub release, cached for 6 hours, and never updates
 * anything itself. Offline or opted out still answers 200 with
 * check_failed / enabled flags. See docs/UPDATING.md. */
export interface UpdateCheck {
  current_version: string
  latest_version: string | null
  update_available: boolean
  security: boolean
  release_url: string
  published_at: string | null
  changelog_excerpt: string
  checked_at: string
  cached: boolean
  check_failed: boolean
  enabled: boolean
  status: 'up_to_date' | 'update_available' | 'check_failed' | 'disabled'
}

export async function fetchUpdateCheck(refresh = false): Promise<UpdateCheck> {
  const { data } = await api.get<UpdateCheck>('/admin/update-check', {
    params: refresh ? { refresh: true } : undefined,
  })
  return data
}

/** Dismissal is per version: hiding v0.5.0 never hides v0.5.1. */
export function updateDismissKey(latestVersion: string): string {
  return `agentos-update-dismissed-${latestVersion}`
}

export function isUpdateDismissed(latestVersion: string | null): boolean {
  if (!latestVersion) return false
  try {
    return localStorage.getItem(updateDismissKey(latestVersion)) === '1'
  } catch {
    return false
  }
}

export function dismissUpdate(latestVersion: string): void {
  try {
    localStorage.setItem(updateDismissKey(latestVersion), '1')
  } catch {
    /* storage unavailable: the banner just shows again next load */
  }
}

/** The instance version from the public /health endpoint (#432).
 * The update check is superuser only, but the version itself is
 * not a secret: /health already returns it to anyone, so About can
 * show it to non-admins while update status stays admin only.
 * /health lives at the origin root, outside the /api/v1 base. */
export async function fetchInstanceVersion(): Promise<string | null> {
  const root = getApiBaseUrl().replace(/\/api\/v1\/?$/, '')
  const { data } = await api.get<{ version?: string }>(`${root}/health`, {
    baseURL: root ? undefined : '',
  })
  return typeof data?.version === 'string' && data.version ? data.version : null
}
