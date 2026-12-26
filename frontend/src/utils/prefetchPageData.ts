import type { QueryClient } from '@tanstack/react-query'
import { keys } from '@/api/keys'
import api from '@/services/api'
import { fetchLogStats } from '@/api/logs'
import {
  fetchAgents,
  fetchEvalSuites,
  fetchGalleryAgents,
  fetchMemorySessions,
  fetchOrchestrators,
  fetchPrompts,
  fetchPublicTools,
  fetchTeams,
  fetchTelemetryStats,
  fetchTools,
  fetchWorkflows,
} from '@/services/graphql'

// Data prefetch on nav intent (sidebar hover/focus): the chunk preload
// alone still left the page sitting on its list skeleton for a full
// API round trip after the click. Prefetching the page's main list
// with the exact query key and fetcher the page itself uses means the
// click lands on data, not a skeleton. React Query dedupes, so a
// hover that turns into a click costs one request total, and fresh
// cache (inside staleTime) costs none.
//
// This module is dynamically imported from the sidebar so the GraphQL
// fetchers stay out of the eager bundle; they already ship in the
// lazy page chunks this prefetch warms.
//
// Only the main list per page. Account pages (providers, keys,
// secrets, budget, evaluations) never prefetch for guests: those
// routes bounce guests to login, and firing their APIs would only
// collect 401s.

const ACCOUNT_PATHS = new Set([
  '/providers', '/keys', '/secrets', '/budget', '/evaluations',
  '/ab-testing', '/iac', '/webhook-debugger', '/admin', '/settings',
])

export function prefetchPageData(
  queryClient: QueryClient,
  pathname: string,
  workspaceId: string | null,
  isGuest: boolean,
): void {
  const path = pathname.replace(/^\/workspaces\/[^/]+/, '') || '/'
  if (isGuest && ACCOUNT_PATHS.has(path)) return
  const wsId = workspaceId
  const prefetch = <T,>(queryKey: readonly unknown[], queryFn: () => Promise<T>) => {
    void queryClient.prefetchQuery({ queryKey, queryFn })
  }

  switch (path) {
    case '/agents':
    case '/playground':
      if (wsId) prefetch(keys.agents(wsId), () => fetchAgents({ workspaceId: wsId }))
      break
    case '/teams':
      if (wsId) prefetch(keys.teams(wsId), () => fetchTeams({ workspaceId: wsId }))
      break
    case '/orchestrators':
      if (wsId) {
        prefetch(keys.orchestrators(wsId), () => fetchOrchestrators({ workspaceId: wsId }))
      }
      break
    case '/workflows':
      if (wsId) prefetch(keys.workflows(wsId), () => fetchWorkflows({ workspaceId: wsId }))
      break
    case '/prompts':
      if (wsId) prefetch(keys.prompts(wsId), () => fetchPrompts({ workspaceId: wsId }))
      break
    case '/tools':
      if (wsId) {
        prefetch(keys.tools(wsId, false), () =>
          fetchTools({ workspaceId: wsId, includeInactive: true }),
        )
      }
      prefetch(keys.publicToolsList(false), () => fetchPublicTools(true))
      break
    case '/connectors':
      if (wsId) {
        prefetch(keys.connectors(wsId), () =>
          api.get(`/workspaces/${wsId}/connectors`).then((r) => r.data),
        )
      }
      break
    case '/mcp':
      prefetch(keys.mcpMarketplace, () => api.get('/mcp/marketplace').then((r) => r.data))
      break
    case '/memory':
      if (wsId) {
        prefetch(keys.memorySessions(wsId), () => fetchMemorySessions({ workspaceId: wsId }))
      }
      break
    case '/artifacts':
      if (wsId) {
        prefetch(keys.artifacts(wsId, ''), () =>
          api
            .get(`/workspaces/${wsId}/artifacts/`, { params: { content_type: undefined } })
            .then((r) => r.data),
        )
      }
      break
    case '/gallery':
      prefetch(keys.gallery, () => fetchGalleryAgents())
      break
    case '/telemetry':
      if (wsId) {
        prefetch(keys.telemetryStats(wsId), () => fetchTelemetryStats({ workspaceId: wsId }))
      }
      break
    case '/logs':
      prefetch(keys.logStats, () => fetchLogStats())
      break
    case '/providers':
      prefetch(keys.providerConfigs, () => api.get('/mcp/providers').then((r) => r.data))
      break
    case '/evaluations':
      if (wsId) prefetch(keys.evalSuites(wsId), () => fetchEvalSuites({ workspaceId: wsId }))
      break
    default:
      break
  }
}
