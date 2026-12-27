/**
 * One streaming helper (T23 F2, the lasting fix for G2): every run chat
 * in the app streams through here, and no page builds a stream URL by
 * hand again.
 *
 * The G2 bug was ChatInterface building `${API_BASE}/api/v1/...` while
 * API_BASE already ends in /api/v1, so every run chat 404d and silently
 * fell back to sync. T2 dropped the extra prefix inline; this module
 * makes the doubling structurally impossible: the base URL is resolved
 * in exactly one place (getApiBaseUrl, the one runtime base URL) and
 * the run path is built in exactly one place (buildRunPath). A
 * regression test asserts the built URL contains /api/v1 exactly once.
 */
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import { useAuthStore } from '@/stores/authStore'

export type RunChatKind = 'agent' | 'team' | 'orchestrator'

/** The run endpoint path, relative to the API base: one builder for the
 * stream URL and the sync fallback, so the two can never disagree. */
export function buildRunPath(
  kind: RunChatKind,
  workspaceId: string,
  targetId: string,
): string {
  const segment =
    kind === 'agent' ? 'agents' : kind === 'team' ? 'teams' : 'orchestrators'
  return `/workspaces/${workspaceId}/${segment}/${targetId}/runs`
}

/** Absolute stream URL for an agent, team, or orchestrator run chat. */
export function buildRunStreamUrl(
  kind: RunChatKind,
  workspaceId: string,
  targetId: string,
): string {
  return `${getApiBaseUrl().replace(/\/+$/, '')}${buildRunPath(kind, workspaceId, targetId)}`
}

/** Absolute stream URL for the plain MCP gateway chat. */
export function buildMcpStreamUrl(): string {
  return `${getApiBaseUrl().replace(/\/+$/, '')}/mcp/chat/stream`
}

/** The continue endpoint path, relative to the API base: resume a
 * paused run, or decide on a pending tool approval
 * ({decision: approve|reject|edit}). Built from the same run path as
 * the run start, so the three run kinds can never disagree about it. */
export function buildRunContinuePath(
  kind: RunChatKind,
  workspaceId: string,
  targetId: string,
  runId: string,
): string {
  return `${buildRunPath(kind, workspaceId, targetId)}/${runId}/continue`
}

/** The cancel endpoint path, relative to the API base: end a run at
 * once when it is pending or parked, or flag a running run to stop
 * before its next turn. Built from the same run path as the run
 * start, so the three run kinds can never disagree about it. */
export function buildRunCancelPath(
  kind: RunChatKind,
  workspaceId: string,
  targetId: string,
  runId: string,
): string {
  return `${buildRunPath(kind, workspaceId, targetId)}/${runId}/cancel`
}

/**
 * POST a JSON body to a stream URL with the current session token.
 * Returns the Response, or null when the fetch itself fails (offline,
 * DNS, refused): the caller treats null exactly like a non-OK
 * response and falls back to sync. Never throws on network failure.
 */
export async function openStream(
  url: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<Response | null> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const token = useAuthStore.getState().accessToken
  if (token) headers.Authorization = `Bearer ${token}`
  return fetch(url, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
  }).catch(() => null)
}

/** Absolute stream URL for the guest demo chat (#466). */
export function buildDemoChatStreamUrl(): string {
  return `${getApiBaseUrl().replace(/\/+$/, '')}/demo/chat`
}

/**
 * POST the guest demo chat stream. Same one-helper rule as run
 * chat: the fetch lives here, never in a page or service. The
 * guest's own provider key rides as a header for this request only.
 * Unlike openStream this returns the Response even when not OK, so
 * the caller can read the server detail (cap, no key) and keep one
 * error path; it only rejects on abort or a dead network.
 */
export async function openDemoChatStream(
  body: unknown,
  apiKey?: string,
  signal?: AbortSignal,
): Promise<Response> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (apiKey) headers['X-Demo-Api-Key'] = apiKey
  const token = useAuthStore.getState().accessToken
  if (token) headers.Authorization = `Bearer ${token}`
  return fetch(buildDemoChatStreamUrl(), {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
  })
}
