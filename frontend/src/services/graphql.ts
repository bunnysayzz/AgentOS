import { GraphQLClient, gql } from 'graphql-request'
import type {
  DashboardStatsQuery,
  DashboardStatsQueryVariables,
  WorkspaceStatsQuery,
  WorkspaceStatsQueryVariables,
} from '@/graphql/generated'
import { useAuthStore } from '@/stores/authStore'
import { logoutToLogin, refreshSessionToken } from '@/services/api'
import { isLocalMode } from '@/utils/localMode'
import { getApiBaseUrl } from '@/utils/runtimeEnv'

/**
 * GraphQL client (PR 4). TanStack Query keeps owning caching and
 * invalidation; this module is only the transport plus the typed
 * fetchers for the migrated Dashboard page. The axios client stays
 * for everything not yet migrated.
 *
 * Auth mirrors the axios interceptor in services/api.ts: the same
 * Bearer token from the auth store goes out on every request (none
 * in local mode, where the backend issues no token), and an
 * UNAUTHENTICATED error gets the same treatment as an axios 401:
 * refresh once and retry, then log out. GraphQL answers auth
 * failures two ways, an HTTP 401 when guest mode is off and a 200
 * with an errors array carrying extensions.code UNAUTHENTICATED,
 * and both are handled here.
 */

// The endpoint lives at the backend root, not under /api/v1: strip the
// REST prefix off the API base URL, so a split-origin deploy
// (VITE_API_URL=http://host:8000/api/v1) and the same-origin default
// (/api/v1) both resolve to <root>/graphql.
export function getGraphQLUrl(): string {
  const base = getApiBaseUrl().replace(/\/$/, '')
  return `${base.replace(/\/api\/v1$/, '')}/graphql`
}

function authHeaders(): Record<string, string> {
  // Local mode: the backend issues no token for the local user, so no
  // Bearer header is ever attached - same rule as the axios interceptor.
  if (isLocalMode()) return {}
  const token = useAuthStore.getState().accessToken
  return token ? { Authorization: `Bearer ${token}` } : {}
}

// graphql-request ships no request timeout: a hung /graphql call used to
// hang the Dashboard on its skeleton forever, with no error and no retry.
// Abort at 30s, the same limit the axios client uses, so a stuck request
// fails fast and the caller can fall back or show an error instead.
export const GRAPHQL_TIMEOUT_MS = 30_000

function fetchWithTimeout(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<Response> {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), GRAPHQL_TIMEOUT_MS)
  return fetch(input, { ...init, signal: controller.signal }).finally(() =>
    clearTimeout(timer),
  )
}

export function isGraphQLUnauthenticatedError(error: unknown): boolean {
  if (typeof error !== 'object' || error === null) return false
  const response = (error as { response?: unknown }).response
  if (typeof response !== 'object' || response === null) return false
  const res = response as { status?: unknown; errors?: unknown }
  if (res.status === 401) return true
  const errors = res.errors
  return (
    Array.isArray(errors) &&
    errors.some(
      (e) =>
        typeof e === 'object' &&
        e !== null &&
        (e as { extensions?: { code?: unknown } }).extensions?.code ===
          'UNAUTHENTICATED',
    )
  )
}

// One in-flight refresh shared by concurrent queries: the Dashboard
// fires dashboardStats and workspaceStats together, and both 401ing
// at once must not mint two tokens or log out twice.
let refreshPromise: Promise<string | null> | null = null
let logoutStarted = false

async function refreshOnce(): Promise<string | null> {
  if (!refreshPromise) {
    refreshPromise = refreshSessionToken().finally(() => {
      refreshPromise = null
    })
  }
  return refreshPromise
}

async function requestGraphQL<T>(
  document: string,
  variables?: Record<string, unknown>,
): Promise<T> {
  const run = () =>
    new GraphQLClient(getGraphQLUrl(), {
      headers: authHeaders(),
      fetch: fetchWithTimeout,
    }).request<T>(document, variables)
  try {
    const result = await run()
    // A success means the session is alive again (fresh login after
    // an earlier logout), so a later UNAUTHENTICATED may redirect again.
    logoutStarted = false
    return result
  } catch (error) {
    if (!isGraphQLUnauthenticatedError(error)) throw error
    // Local mode has no session to refresh and no login page; guests
    // browsing without a token render guest states. Same pass-through
    // as the axios interceptor.
    if (isLocalMode() || !useAuthStore.getState().accessToken) throw error
    const fresh = await refreshOnce()
    if (!fresh) {
      if (!logoutStarted) {
        logoutStarted = true
        await logoutToLogin('/dashboard')
      }
      throw error
    }
    const retried = await run()
    logoutStarted = false
    return retried
  }
}

export const DASHBOARD_STATS_QUERY = gql`
  query DashboardStats($workspaceId: ID, $days: Int) {
    dashboardStats(workspaceId: $workspaceId, days: $days) {
      workspaceCount
      modelCount
      callCount
      totalTokens
      totalCostUsd
      keyCount
      configuredProviders
      firstWs
      isGuest
      isDemo
      demoAvailable
      demoWorkspace {
        id
        name
      }
      workspaces {
        id
        name
        role
        createdAt
      }
      workspace {
        agentCount
        workflowCount
        promptCount
        toolCount
        teamCount
        secretCount
        artifactCount
        telemetryEvents
        telemetryErrors
        callCount
        totalTokens
        totalCostUsd
        runCount
        recentRuns {
          runId
          agentId
          agentName
          status
          model
          totalTokens
          costUsd
          createdAt
        }
      }
    }
  }
`

export const WORKSPACE_STATS_QUERY = gql`
  query WorkspaceStats($workspaceId: ID!) {
    workspaceStats(workspaceId: $workspaceId) {
      agentCount
      workflowCount
      promptCount
      toolCount
      artifactCount
      secretCount
      memberCount
    }
  }
`

/** Aggregate dashboard numbers. REST twin: GET /api/v1/dashboard/stats. */
export async function fetchDashboardStats(
  variables: DashboardStatsQueryVariables,
): Promise<DashboardStatsQuery['dashboardStats']> {
  const data = await requestGraphQL<DashboardStatsQuery>(
    DASHBOARD_STATS_QUERY,
    variables,
  )
  return data.dashboardStats
}

/** Resource counts for one workspace. REST twin: GET /workspaces/{id}/stats. */
export async function fetchWorkspaceStats(
  variables: WorkspaceStatsQueryVariables,
): Promise<WorkspaceStatsQuery['workspaceStats']> {
  const data = await requestGraphQL<WorkspaceStatsQuery>(
    WORKSPACE_STATS_QUERY,
    variables,
  )
  return data.workspaceStats
}
