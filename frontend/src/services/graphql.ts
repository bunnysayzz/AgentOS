import type { EvalResult, TestCase } from '@/components/evaluations/types'
import type {
  AbTestResultsQuery,
  AbTestResultsQueryVariables,
  AbTestsQuery,
  AbTestsQueryVariables,
  AgentsQuery,
  AgentsQueryVariables,
  ApiKeysQuery,
  AuditLogsQuery,
  AuditLogsQueryVariables,
  BudgetQuery,
  BudgetQueryVariables,
  CanvasExecutionQuery,
  CanvasExecutionQueryVariables,
  CanvasRunsQuery,
  CanvasRunsQueryVariables,
  CanvasTraceQuery,
  CanvasTraceQueryVariables,
  CostBreakdownQuery,
  CostBreakdownQueryVariables,
  CostSummaryQuery,
  CostSummaryQueryVariables,
  DashboardStatsQuery,
  DashboardStatsQueryVariables,
  EvalRunsQuery,
  EvalRunsQueryVariables,
  EvalSuitesQuery,
  EvalSuitesQueryVariables,
  ExecuteCanvasWorkflowMutation,
  ExecuteCanvasWorkflowMutationVariables,
  GalleryAgentsQuery,
  McpToolsQuery,
  McpToolsQueryVariables,
  MemorySearchQuery,
  MemorySearchQueryVariables,
  MemorySessionQuery,
  MemorySessionQueryVariables,
  MemorySessionsQuery,
  MemorySessionsQueryVariables,
  MyInvitesQuery,
  OrchestratorsQuery,
  OrchestratorsQueryVariables,
  PromptsQuery,
  PromptsQueryVariables,
  PublicToolsQuery,
  RunCanvasSingleNodeMutation,
  RunCanvasSingleNodeMutationVariables,
  StartCanvasWorkflowMutation,
  StartCanvasWorkflowMutationVariables,
  StorageSettingsQuery,
  TeamsQuery,
  TeamsQueryVariables,
  TelemetryEventsQuery,
  TelemetryEventsQueryVariables,
  TelemetryStatsQuery,
  TelemetryStatsQueryVariables,
  ToolsQuery,
  ToolsQueryVariables,
  ViewerQuery,
  WorkflowsQuery,
  WorkflowsQueryVariables,
  WorkspaceStatsQuery,
  WorkspaceStatsQueryVariables,
  WorkspacesQuery,
} from '@/graphql/generated'
import { useAuthStore } from '@/stores/authStore'
import { logoutToLogin, refreshSessionToken } from '@/services/api'
import { isLocalMode } from '@/utils/localMode'
import { getApiBaseUrl } from '@/utils/runtimeEnv'

// Documents are plain strings. The gql tag only marks them for
// codegen, which scans this file, so it joins the template as-is.
// (graphql-request used to provide this tag and the transport; its
// peer range stops at graphql 16, so the transport below is a small
// fetch helper and the tag lives here.)
export function gql(
  strings: TemplateStringsArray,
  ...values: unknown[]
): string {
  return strings.reduce(
    (acc, s, i) => acc + s + (values[i] !== undefined ? String(values[i]) : ''),
    '',
  )
}

/**
 * GraphQL client (PR 4). TanStack Query keeps owning caching and
 * invalidation; this module is only the transport plus the typed
 * fetchers for the migrated Dashboard page (PR 4) and the list pages
 * (PR 9). The axios client stays for everything not yet migrated.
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
// REST prefix off the API base URL, so the same-origin default
// (/api/v1) resolves to <root>/graphql.
//
// The same-origin default is relative, so resolve it against the
// page origin; an absolute VITE_API_URL passes through untouched.
// fetch accepts relative URLs, but an absolute one keeps the endpoint
// identical in tests, workers and the browser.
export function getGraphQLUrl(): string {
  const base = getApiBaseUrl().replace(/\/$/, '')
  const path = `${base.replace(/\/api\/v1$/, '')}/graphql`
  if (
    path.startsWith('/') &&
    typeof window !== 'undefined' &&
    window.location?.origin &&
    window.location.origin !== 'null'
  ) {
    return `${window.location.origin}${path}`
  }
  return path
}

function authHeaders(): Record<string, string> {
  // Local mode: the backend issues no token for the local user, so no
  // Bearer header is ever attached - same rule as the axios interceptor.
  if (isLocalMode()) return {}
  const token = useAuthStore.getState().accessToken
  return token ? { Authorization: `Bearer ${token}` } : {}
}

// No request timeout by default: a hung /graphql call used to
// hang the Dashboard on its skeleton forever, with no error and no retry.
// Abort at 10s, not 30s: the dashboard already falls back to REST on a
// GraphQL failure, and with react-query retry off the worst case is one
// 10s GraphQL attempt plus one 10s REST attempt before the error card,
// instead of two sequential 30s transports each retried (~120s).
export const GRAPHQL_TIMEOUT_MS = 10_000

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
  const run = async (): Promise<T> => {
    const response = await fetchWithTimeout(getGraphQLUrl(), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify({ query: document, variables }),
    })
    const payload = (await response.json().catch(() => null)) as {
      data?: T
      detail?: unknown
      errors?: Array<{ message?: string; extensions?: { code?: string } }>
    } | null
    // Partial data with errors is a real GraphQL answer (a nullable
    // field failed, the rest resolved): return the data, like the
    // old transport did when data was present. Errors with no data,
    // or a non-2xx status, throw in the shape callers already parse:
    // { response: { status, errors } }.
    if (response.ok && payload && payload.data !== undefined && payload.data !== null) {
      return payload.data
    }
    if (response.ok && payload && !payload.errors?.length) {
      return payload.data as T
    }
    // A failure before resolvers run (auth/context quota, API-key
    // 403) answers REST-shaped {detail}, not GraphQL errors. Keep
    // that detail instead of dropping it into a generic status line,
    // and tag quota 429s so list pages show the quota card (#553).
    const detail = typeof payload?.detail === 'string' ? payload.detail : undefined
    const errors = payload?.errors?.length
      ? payload.errors
      : [
          {
            message: detail ?? `GraphQL request failed with status ${response.status}`,
            ...(response.status === 429 && detail && /quota/i.test(detail)
              ? { extensions: { code: 'QUOTA_EXHAUSTED' } }
              : {}),
          },
        ]
    throw Object.assign(
      new Error(errors[0]?.message || 'GraphQL request failed'),
      { response: { status: response.status, errors } },
    )
  }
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
      failedCallCount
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
        failedCallCount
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
          failedCalls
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

// ── PR 9: list-page fetchers ──────────────────────────────────────────
// One fetcher per list page. Each returns the page's existing REST shape
// (snake_case), mapped from the GraphQL connection nodes, so the page
// change is only the queryFn. Enum values come back UPPER from GraphQL
// and are lowercased here to match what REST returned. Lists cap at
// first: 100, the Relay max; REST returned everything, and lists over
// 100 rows need cursor pagination in a later PR.

export interface ListAgent {
  id: string
  name: string
  description?: string
  system_prompt?: string
  prompt_id?: string | null
  prompt_version?: number | null
  status: string
  model_name: string
  model_provider?: string
  tool_ids?: string[]
  config?: Record<string, unknown>
  created_at: string
  published?: boolean
}

export const AGENTS_QUERY = gql`
  query Agents($workspaceId: ID!) {
    agents(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          description
          systemPrompt
          promptId
          promptVersion
          modelProvider
          modelName
          status
          toolIds
          config
          createdAt
          published
        }
      }
    }
  }
`

/** Workspace agents, newest first. REST twin: GET /workspaces/{id}/agents/. */
export async function fetchAgents(
  variables: AgentsQueryVariables,
): Promise<ListAgent[]> {
  const data = await requestGraphQL<AgentsQuery>(AGENTS_QUERY, variables)
  return (data.agents?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description ?? undefined,
      system_prompt: n.systemPrompt ?? undefined,
      prompt_id: n.promptId ?? null,
      prompt_version: n.promptVersion ?? null,
      status: n.status.toLowerCase(),
      model_name: n.modelName,
      model_provider: n.modelProvider,
      tool_ids: n.toolIds ?? undefined,
      config: (n.config as Record<string, unknown> | undefined) ?? undefined,
      created_at: n.createdAt,
      published: n.published,
    }
  })
}

export interface ListOrchestratorMember {
  agent_id: string
  agent_name?: string
  role: string
  description?: string
  tool_name?: string
  order?: number
  deleted?: boolean
}

export interface ListOrchestrator {
  id: string
  name: string
  description?: string
  supervisor_agent_id?: string | null
  supervisor_agent_name?: string | null
  supervisor_deleted?: boolean
  members: ListOrchestratorMember[]
  strategy: string
  max_handoffs: number
  max_retries_per_member: number
  created_at: string
}

export const ORCHESTRATORS_QUERY = gql`
  query Orchestrators($workspaceId: ID!) {
    orchestrators(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          description
          supervisorAgentId
          supervisorAgentName
          supervisorDeleted
          members {
            agentId
            agentName
            role
            description
            toolName
            order
            deleted
          }
          strategy
          maxHandoffs
          maxRetriesPerMember
          createdAt
        }
      }
    }
  }
`

/** Workspace orchestrators. REST twin: GET /workspaces/{id}/orchestrators. */
export async function fetchOrchestrators(
  variables: OrchestratorsQueryVariables,
): Promise<ListOrchestrator[]> {
  const data = await requestGraphQL<OrchestratorsQuery>(
    ORCHESTRATORS_QUERY,
    variables,
  )
  return (data.orchestrators?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description ?? undefined,
      supervisor_agent_id: n.supervisorAgentId ?? null,
      supervisor_agent_name: n.supervisorAgentName ?? undefined,
      supervisor_deleted: n.supervisorDeleted ?? false,
      members: n.members.map((m) => ({
        agent_id: m.agentId,
        agent_name: m.agentName ?? undefined,
        role: m.role,
        description: m.description ?? undefined,
        tool_name: m.toolName ?? undefined,
        order: m.order,
        deleted: m.deleted ?? false,
      })),
      strategy: n.strategy,
      max_handoffs: n.maxHandoffs,
      max_retries_per_member: n.maxRetriesPerMember,
      created_at: n.createdAt,
    }
  })
}

export interface ListTeamMember {
  agent_id: string
  agent_name?: string
  role: string
  description?: string
  tool_name?: string
}

export interface ListTeam {
  id: string
  name: string
  description?: string
  supervisor_agent_id: string
  members: ListTeamMember[]
  routing_mode: string
  max_handoffs: number
  max_retries_per_member: number
  created_at: string
}

export const TEAMS_QUERY = gql`
  query Teams($workspaceId: ID!) {
    teams(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          description
          supervisorAgentId
          members {
            agentId
            agentName
            role
            description
            toolName
          }
          routingMode
          maxHandoffs
          maxRetriesPerMember
          createdAt
        }
      }
    }
  }
`

/** Workspace teams. REST twin: GET /workspaces/{id}/teams. */
export async function fetchTeams(
  variables: TeamsQueryVariables,
): Promise<ListTeam[]> {
  const data = await requestGraphQL<TeamsQuery>(TEAMS_QUERY, variables)
  return (data.teams?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description ?? undefined,
      supervisor_agent_id: n.supervisorAgentId,
      members: n.members.map((m) => ({
        agent_id: m.agentId,
        agent_name: m.agentName ?? undefined,
        role: m.role,
        description: m.description ?? undefined,
        tool_name: m.toolName ?? undefined,
      })),
      routing_mode: n.routingMode,
      max_handoffs: n.maxHandoffs,
      max_retries_per_member: n.maxRetriesPerMember,
      created_at: n.createdAt,
    }
  })
}

export interface ListTool {
  id: string
  name: string
  slug: string
  description?: string
  tool_type: string
  source?: string | null
  schema_definition?: Record<string, unknown> | null
  parameters?: Record<string, unknown> | null
  auth_type?: string
  has_auth_config?: boolean
  config_status?: string
  config_hint?: string | null
  is_active?: boolean
  retry_config?: Record<string, unknown> | null
  tags?: string[] | null
  design?: import('@/components/FunctionDesign').FunctionDesignReport | null
  created_at: string
}

export const TOOLS_QUERY = gql`
  query Tools($workspaceId: ID!, $includeInactive: Boolean, $after: String) {
    tools(workspaceId: $workspaceId, first: 100, after: $after, includeInactive: $includeInactive) {
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          id
          name
          slug
          description
          toolType
          source
          schemaDefinition
          parameters
          authType
          hasAuthConfig
          configStatus
          configHint
          isActive
          retryConfig
          tags
          design
          createdAt
        }
      }
    }
  }
`

function mapTool(
  n: ToolsQuery['tools']['edges'][number]['node'],
): ListTool {
  return {
    id: n.id,
    name: n.name,
    slug: n.slug ?? '',
    description: n.description ?? undefined,
    tool_type: n.toolType,
    source: n.source ?? null,
    schema_definition: (n.schemaDefinition as Record<string, unknown> | null) ?? null,
    parameters: (n.parameters as Record<string, unknown> | null) ?? null,
    auth_type: n.authType,
    has_auth_config: Boolean((n as { hasAuthConfig?: boolean }).hasAuthConfig),
    config_status: (n as { configStatus?: string }).configStatus ?? 'configured',
    config_hint: (n as { configHint?: string | null }).configHint ?? null,
    is_active: n.isActive,
    retry_config: (n.retryConfig as Record<string, unknown> | null) ?? null,
    tags: n.tags ?? null,
    design: (n.design as ListTool['design']) ?? null,
    created_at: n.createdAt,
  }
}

interface ToolPageInfo {
  hasNextPage?: boolean | null
  endCursor?: string | null
}

// The generated query types predate pageInfo/after on these two
// queries; the page shape is read through this local view until
// codegen is rerun.
type ToolConnectionPage<Node> = {
  pageInfo?: ToolPageInfo | null
  edges?: Array<{ node: Node }> | null
}

/** Walk a Relay connection to the end (#446): a workspace with more
 * than 100 tools used to lose everything past the first page.
 * Stops on a missing or repeating cursor so a bad pageInfo can
 * never loop forever. */
async function fetchAllToolPages<Node>(
  fetchPage: (after: string | null) => Promise<ToolConnectionPage<Node> | null | undefined>,
): Promise<Node[]> {
  const nodes: Node[] = []
  let after: string | null = null
  for (let page = 0; page < 50; page += 1) {
    const connection = await fetchPage(after)
    for (const edge of connection?.edges ?? []) nodes.push(edge.node)
    const pageInfo = connection?.pageInfo
    if (!pageInfo?.hasNextPage || !pageInfo.endCursor || pageInfo.endCursor === after) break
    after = pageInfo.endCursor
  }
  return nodes
}

/** Workspace tools. REST twin: GET /workspaces/{id}/tools. */
export async function fetchTools(
  variables: ToolsQueryVariables,
): Promise<ListTool[]> {
  const nodes = await fetchAllToolPages(async (after) => {
    const data = await requestGraphQL<ToolsQuery>(TOOLS_QUERY, { ...variables, after })
    return data.tools as ToolConnectionPage<ToolsQuery['tools']['edges'][number]['node']>
  })
  return nodes.map((n) => mapTool(n))
}

export const PUBLIC_TOOLS_QUERY = gql`
  query PublicTools($after: String, $includeInactive: Boolean) {
    publicTools(first: 100, after: $after, includeInactive: $includeInactive) {
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          id
          name
          slug
          description
          toolType
          source
          schemaDefinition
          parameters
          authType
          hasAuthConfig
          configStatus
          configHint
          isActive
          retryConfig
          tags
          design
          createdAt
        }
      }
    }
  }
`

/** Public tools. REST twin: GET /tools/public.
 * ``includeInactive`` mirrors fetchTools so the Tools page "Show
 * disabled" toggle can surface a disabled public tool too. */
export async function fetchPublicTools(
  includeInactive?: boolean,
): Promise<ListTool[]> {
  const nodes = await fetchAllToolPages(async (after) => {
    const data = await requestGraphQL<PublicToolsQuery>(PUBLIC_TOOLS_QUERY, {
      after,
      includeInactive: includeInactive ?? null,
    })
    return data.publicTools as ToolConnectionPage<
      PublicToolsQuery['publicTools']['edges'][number]['node']
    >
  })
  return nodes.map((n) => mapTool(n))
}

export interface ListMcpTool {
  id: string
  name: string
  slug: string
  description?: string
  tool_type: string
  server_id: string
  server_name: string
  schema_definition?: Record<string, unknown> | null
  design?: import('@/components/FunctionDesign').FunctionDesignReport | null
}

export const MCP_TOOLS_QUERY = gql`
  query McpTools($workspaceId: ID!, $after: String) {
    mcpTools(workspaceId: $workspaceId, first: 100, after: $after) {
      pageInfo {
        hasNextPage
        endCursor
      }
      edges {
        node {
          id
          name
          slug
          description
          toolType
          serverId
          serverName
          schemaDefinition
          design
        }
      }
    }
  }
`

/** MCP tools in a workspace. REST twin: GET /workspaces/{id}/mcp-tools. */
export async function fetchMcpTools(
  variables: McpToolsQueryVariables,
): Promise<ListMcpTool[]> {
  const nodes = await fetchAllToolPages(async (after) => {
    const data = await requestGraphQL<McpToolsQuery>(MCP_TOOLS_QUERY, { ...variables, after })
    return data.mcpTools as ToolConnectionPage<McpToolsQuery['mcpTools']['edges'][number]['node']>
  })
  return nodes.map((n) => {
    return {
      id: n.id,
      name: n.name,
      slug: n.slug,
      description: n.description ?? undefined,
      tool_type: n.toolType,
      server_id: n.serverId,
      server_name: n.serverName,
      schema_definition: (n.schemaDefinition as Record<string, unknown> | null) ?? null,
      design: (n.design as ListMcpTool['design']) ?? null,
    }
  })
}

export interface ListPrompt {
  id: string
  name: string
  slug: string
  description?: string
  current_version: number
  labels?: { staging?: number; production?: number }
  created_at: string
}

export const PROMPTS_QUERY = gql`
  query Prompts($workspaceId: ID!) {
    prompts(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          slug
          description
          currentVersion
          stagingVersion
          productionVersion
          createdAt
        }
      }
    }
  }
`

/** Workspace prompts. REST twin: GET /workspaces/{id}/prompts. */
export async function fetchPrompts(
  variables: PromptsQueryVariables,
): Promise<ListPrompt[]> {
  const data = await requestGraphQL<PromptsQuery>(PROMPTS_QUERY, variables)
  return (data.prompts?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      slug: n.slug ?? '',
      description: n.description ?? undefined,
      current_version: n.currentVersion,
      labels: {
        ...(n.stagingVersion != null ? { staging: n.stagingVersion } : {}),
        ...(n.productionVersion != null ? { production: n.productionVersion } : {}),
      },
      created_at: n.createdAt,
    }
  })
}

export interface ListMemoryEntry {
  id: string
  session_id: string
  role: string
  content: string
  memory_type: string
  importance_score?: number
  pinned?: boolean
  valid_from?: string | null
  valid_to?: string | null
  superseded_by?: string | null
  created_at: string
}

function mapMemoryEntry(
  n: MemorySessionQuery['memorySession']['entries']['edges'][number]['node'],
  fallbackSessionId: string,
): ListMemoryEntry {
  return {
    id: n.id,
    session_id: n.sessionId ?? fallbackSessionId,
    role: n.role,
    content: n.content,
    memory_type: n.memoryType,
    importance_score: n.importanceScore ?? undefined,
    pinned: n.pinned,
    valid_from: (n as { validFrom?: string | null }).validFrom ?? null,
    valid_to: (n as { validTo?: string | null }).validTo ?? null,
    superseded_by: (n as { supersededBy?: string | null }).supersededBy ?? null,
    created_at: n.createdAt,
  }
}

export interface ListMemorySession {
  session_id: string
  entry_count: number
  first_created_at: string | null
  last_created_at: string | null
  agent_ids: string[]
  preview: string | null
}

export const MEMORY_SESSIONS_QUERY = gql`
  query MemorySessions($workspaceId: ID!) {
    memorySessions(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          sessionId
          entryCount
          firstCreatedAt
          lastCreatedAt
          agentIds
          preview
        }
      }
    }
  }
`

/** Memory sessions. REST twin: GET /workspaces/{id}/memory/sessions. */
export async function fetchMemorySessions(
  variables: MemorySessionsQueryVariables,
): Promise<ListMemorySession[]> {
  const data = await requestGraphQL<MemorySessionsQuery>(
    MEMORY_SESSIONS_QUERY,
    variables,
  )
  return (data.memorySessions?.edges ?? []).map((e) => {
    const n = e.node
    return {
      session_id: n.sessionId,
      entry_count: n.entryCount,
      first_created_at: n.firstCreatedAt,
      last_created_at: n.lastCreatedAt,
      agent_ids: n.agentIds ?? [],
      preview: n.preview,
    }
  })
}

export const MEMORY_SESSION_QUERY = gql`
  query MemorySession($workspaceId: ID!, $sessionId: String!) {
    memorySession(workspaceId: $workspaceId, sessionId: $sessionId) {
      entries(first: 100) {
        edges {
          node {
            id
            sessionId
            role
            content
            memoryType
            importanceScore
            pinned
            validFrom
            validTo
            supersededBy
            createdAt
          }
        }
      }
    }
  }
`

/** Entries of one memory session. REST twin: GET /workspaces/{id}/memory/sessions/{sessionId}. */
export async function fetchMemorySessionEntries(
  variables: MemorySessionQueryVariables,
): Promise<ListMemoryEntry[]> {
  const data = await requestGraphQL<MemorySessionQuery>(
    MEMORY_SESSION_QUERY,
    variables,
  )
  return (data.memorySession?.entries?.edges ?? []).map((e) =>
    mapMemoryEntry(e.node, variables.sessionId),
  )
}

export const MEMORY_SEARCH_QUERY = gql`
  query MemorySearch($workspaceId: ID!, $query: String!) {
    searchMemory(workspaceId: $workspaceId, query: $query, first: 50) {
      edges {
        node {
          id
          sessionId
          role
          content
          memoryType
          importanceScore
          pinned
          validFrom
          validTo
          supersededBy
          createdAt
        }
      }
    }
  }
`

/** Memory search. REST twin: GET /workspaces/{id}/memory/search. */
export async function fetchMemorySearch(
  variables: MemorySearchQueryVariables,
): Promise<ListMemoryEntry[]> {
  const data = await requestGraphQL<MemorySearchQuery>(
    MEMORY_SEARCH_QUERY,
    variables,
  )
  return (data.searchMemory?.edges ?? []).map((e) =>
    mapMemoryEntry(e.node, ''),
  )
}

export interface ListTelemetryEvent {
  id: string
  event_name: string
  event_type: string
  severity: string
  duration_ms?: number
  cost_usd?: number
  created_at: string
}

export const TELEMETRY_EVENTS_QUERY = gql`
  query TelemetryEvents($workspaceId: ID!, $severity: EventSeverity, $executionId: ID) {
    telemetryEvents(workspaceId: $workspaceId, severity: $severity, executionId: $executionId, first: 50) {
      edges {
        node {
          id
          eventName
          eventType
          severity
          durationMs
          costUsd
          createdAt
        }
      }
    }
  }
`

/**
 * Telemetry events, newest first. REST twin: GET /workspaces/{id}/events.
 * The page passes the severity filter as a lowercase string; the
 * GraphQL enum is UPPER, so it is converted here. `executionId` is the
 * per-run deep link (?run= on the Telemetry page): for standalone runs
 * the event execution_id equals the run id.
 */
export async function fetchTelemetryEvents(variables: {
  workspaceId: string
  severity?: string | null
  executionId?: string | null
}): Promise<ListTelemetryEvent[]> {
  const data = await requestGraphQL<TelemetryEventsQuery>(
    TELEMETRY_EVENTS_QUERY,
    {
      workspaceId: variables.workspaceId,
      severity: variables.severity
        ? (variables.severity.toUpperCase() as TelemetryEventsQueryVariables['severity'])
        : null,
      executionId: variables.executionId ?? null,
    },
  )
  return (data.telemetryEvents?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      event_name: n.eventName,
      event_type: n.eventType,
      severity: n.severity.toLowerCase(),
      duration_ms: n.durationMs ?? undefined,
      cost_usd: n.costUsd ?? undefined,
      created_at: n.createdAt,
    }
  })
}

export interface TelemetryStatsRow {
  total_events: number
  errors: number
  total_cost_usd: number
  avg_duration_ms: number
  agent_runs: number
  llm_calls: number
  total_tokens: number
  events_by_type: Record<string, number>
}

// The dashboard window, in one place: usage cards, recent runs and
// telemetry all read the last 7 days, while the Budget page reads the
// calendar month. The two windows disagree by design near a month
// boundary, so the dashboard labels say "last 7 days" and the Budget
// page says "this month" instead of silently showing different totals.
export const DASHBOARD_WINDOW_DAYS = 7

export const TELEMETRY_STATS_QUERY = gql`
  query TelemetryStats($workspaceId: ID!, $days: Int) {
    telemetryStats(workspaceId: $workspaceId, days: $days) {
      totalEvents
      errors
      totalCostUsd
      avgDurationMs
      agentRuns
      llmCalls
      totalTokens
      eventsByType
    }
  }
`

/** Telemetry stats (dashboard window). REST twin: GET /workspaces/{id}/events/stats. */
export async function fetchTelemetryStats(
  variables: TelemetryStatsQueryVariables,
): Promise<TelemetryStatsRow> {
  const data = await requestGraphQL<TelemetryStatsQuery>(
    TELEMETRY_STATS_QUERY,
    { ...variables, days: variables.days ?? 7 },
  )
  const s = data.telemetryStats
  return {
    total_events: s.totalEvents,
    errors: s.errors,
    total_cost_usd: s.totalCostUsd,
    avg_duration_ms: s.avgDurationMs,
    agent_runs: s.agentRuns,
    llm_calls: s.llmCalls,
    total_tokens: s.totalTokens,
    events_by_type: (s.eventsByType as Record<string, number> | null) ?? {},
  }
}

export interface ListAuditLog {
  id: string
  action: string
  resource_type: string
  resource_id?: string
  created_at: string
}

export const AUDIT_LOGS_QUERY = gql`
  query AuditLogs($workspaceId: ID!) {
    auditLogs(workspaceId: $workspaceId, first: 50) {
      edges {
        node {
          id
          action
          resourceType
          resourceId
          createdAt
        }
      }
    }
  }
`

/** Audit log, newest first. REST twin: GET /workspaces/{id}/audit-logs. */
export async function fetchAuditLogs(
  variables: AuditLogsQueryVariables,
): Promise<ListAuditLog[]> {
  const data = await requestGraphQL<AuditLogsQuery>(AUDIT_LOGS_QUERY, variables)
  return (data.auditLogs?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      action: n.action.toLowerCase(),
      resource_type: n.resourceType,
      resource_id: n.resourceId ?? undefined,
      created_at: n.createdAt,
    }
  })
}

export interface ListWorkflow {
  id: string
  name: string
  description?: string
  status: string
  trigger_type?: string
  schedule_cron?: string
  dag_definition?: { nodes?: { id?: string; type?: string; name?: string; config?: unknown }[]; edges?: { source?: string; target?: string }[] }
  created_at: string
}

export const WORKFLOWS_QUERY = gql`
  query Workflows($workspaceId: ID!) {
    workflows(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          description
          status
          triggerType
          scheduleCron
          dagDefinition
          createdAt
        }
      }
    }
  }
`

/** Workspace workflows. REST twin: GET /workspaces/{id}/workflows/. */
export async function fetchWorkflows(
  variables: WorkflowsQueryVariables,
): Promise<ListWorkflow[]> {
  const data = await requestGraphQL<WorkflowsQuery>(WORKFLOWS_QUERY, variables)
  return (data.workflows?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description ?? undefined,
      status: n.status.toLowerCase(),
      trigger_type: n.triggerType ?? undefined,
      schedule_cron: n.scheduleCron ?? undefined,
      dag_definition: (n.dagDefinition as ListWorkflow['dag_definition'] | undefined) ?? undefined,
      created_at: n.createdAt,
    }
  })
}

export interface ListWorkspace {
  id: string
  name: string
  slug: string
  description?: string
  is_personal: boolean
  role?: string
  created_at: string
}

export const WORKSPACES_QUERY = gql`
  query Workspaces {
    workspaces(first: 100) {
      edges {
        node {
          id
          name
          slug
          description
          role
          createdAt
        }
      }
    }
  }
`

/**
 * Workspaces the user can access. REST twin: GET /workspaces/.
 * REST never returned is_personal either (the response model has no
 * such field), so it maps to false, exactly as the page saw before.
 */
export async function fetchWorkspaces(): Promise<ListWorkspace[]> {
  const data = await requestGraphQL<WorkspacesQuery>(WORKSPACES_QUERY)
  return (data.workspaces?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      slug: n.slug,
      description: n.description ?? undefined,
      is_personal: false,
      role: n.role ?? undefined,
      created_at: n.createdAt,
    }
  })
}

export interface ViewerProfile {
  id: string
  email: string
  username: string
  full_name: string | null
  avatar_url: string | null
  is_active: boolean
  is_superuser: boolean
  is_verified: boolean
  totp_enabled?: boolean
  last_login_at: string | null
  created_at: string
  updated_at: string | null
}

export const VIEWER_QUERY = gql`
  query Viewer {
    viewer {
      id
      email
      username
      fullName
      avatarUrl
      isActive
      isSuperuser
      isVerified
      totpEnabled
      lastLoginAt
      createdAt
      updatedAt
    }
  }
`

/** Signed-in user. REST twin: GET /users/me. */
export async function fetchViewer(): Promise<ViewerProfile> {
  const data = await requestGraphQL<ViewerQuery>(VIEWER_QUERY)
  const u = data.viewer
  return {
    id: u.id,
    email: u.email,
    username: u.username,
    full_name: u.fullName,
    avatar_url: u.avatarUrl,
    is_active: u.isActive,
    is_superuser: u.isSuperuser,
    is_verified: u.isVerified,
    totp_enabled: u.totpEnabled,
    last_login_at: u.lastLoginAt,
    created_at: u.createdAt,
    updated_at: u.updatedAt,
  }
}

export interface ListApiKey {
  id: string
  name: string
  key_prefix: string
  is_active: boolean
  scopes: string | null
  last_used_at: string | null
  expires_at: string | null
  created_at: string
  grace_expires_at: string | null
  rotated_from: string | null
  rotated_to: string | null
}

export const API_KEYS_QUERY = gql`
  query ApiKeys {
    apiKeys(first: 100) {
      edges {
        node {
          id
          name
          keyPrefix
          isActive
          scopes
          lastUsedAt
          expiresAt
          createdAt
          graceExpiresAt
          rotatedFrom
          rotatedTo
        }
      }
    }
  }
`

/**
 * API keys. REST twin: GET /api-keys/. REST stores scopes as one
 * comma-joined string; GraphQL returns the list, joined back here.
 */
export async function fetchApiKeys(): Promise<ListApiKey[]> {
  const data = await requestGraphQL<ApiKeysQuery>(API_KEYS_QUERY)
  return (data.apiKeys?.edges ?? []).map((e) => {
    // grace/rotation fields are newer than the generated type.
    const n = e.node as typeof e.node & {
      graceExpiresAt?: string | null
      rotatedFrom?: string | null
      rotatedTo?: string | null
    }
    return {
      id: n.id,
      name: n.name,
      key_prefix: n.keyPrefix,
      is_active: n.isActive,
      scopes: n.scopes.length > 0 ? n.scopes.join(',') : null,
      last_used_at: n.lastUsedAt,
      expires_at: n.expiresAt,
      created_at: n.createdAt,
      grace_expires_at: n.graceExpiresAt ?? null,
      rotated_from: n.rotatedFrom ?? null,
      rotated_to: n.rotatedTo ?? null,
    }
  })
}

export interface GraphQLStorageSettings {
  provider: string
  endpoint_url: string
  bucket: string
  region: string
  access_key_id: string
  addressing_style: string
  key_prefix: string
  secret_configured: boolean
  secret_source: 'env' | 'file' | 'saved' | 'none'
  sources: Record<string, string>
  locked: Record<string, boolean>
}

export const STORAGE_SETTINGS_QUERY = gql`
  query StorageSettings {
    storageSettings {
      provider
      endpointUrl
      bucket
      region
      accessKeyId
      addressingStyle
      keyPrefix
      secretConfigured
      secretSource
      sources
      locked
    }
  }
`

/** Object storage settings. REST twin: GET /admin/settings/storage. */
export async function fetchStorageSettingsGraphQL(): Promise<GraphQLStorageSettings> {
  const data = await requestGraphQL<StorageSettingsQuery>(STORAGE_SETTINGS_QUERY)
  const s = data.storageSettings
  return {
    provider: s.provider,
    endpoint_url: s.endpointUrl ?? '',
    bucket: s.bucket ?? '',
    region: s.region ?? '',
    access_key_id: s.accessKeyId ?? '',
    addressing_style: s.addressingStyle ?? '',
    key_prefix: s.keyPrefix ?? '',
    secret_configured: s.secretConfigured,
    secret_source: s.secretSource as GraphQLStorageSettings['secret_source'],
    sources: (s.sources as Record<string, string> | null) ?? {},
    locked: (s.locked as Record<string, boolean> | null) ?? {},
  }
}

export interface ListGalleryAgent {
  id: string
  name: string
  description?: string | null
  system_prompt?: string | null
  model_provider: string
  model_name: string
  temperature?: number
  max_tokens?: number
  status: string
  author_username: string
  workspace_name: string
  tool_count?: number
  published_at?: string | null
  created_at?: string
}

export const GALLERY_AGENTS_QUERY = gql`
  query GalleryAgents {
    galleryAgents(first: 100) {
      edges {
        node {
          id
          name
          description
          systemPrompt
          modelProvider
          modelName
          temperature
          maxTokens
          status
          authorUsername
          workspaceName
          toolCount
          publishedAt
          createdAt
        }
      }
    }
  }
`

/**
 * Community gallery. REST twin: GET /gallery/. REST never returned
 * tags, clone_count or featured either, so they stay unset here, as
 * the page saw before.
 */
export async function fetchGalleryAgents(): Promise<ListGalleryAgent[]> {
  const data = await requestGraphQL<GalleryAgentsQuery>(GALLERY_AGENTS_QUERY)
  return (data.galleryAgents?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description,
      system_prompt: n.systemPrompt,
      model_provider: n.modelProvider,
      model_name: n.modelName,
      temperature: n.temperature,
      max_tokens: n.maxTokens,
      status: n.status,
      author_username: n.authorUsername,
      workspace_name: n.workspaceName,
      tool_count: n.toolCount,
      published_at: n.publishedAt,
      created_at: n.createdAt,
    }
  })
}

export interface BudgetCheckRow {
  budget: {
    monthly_limit_usd: number | null
    daily_limit_usd: number | null
    alert_threshold_pct: number
    hard_limit: boolean
    alert_webhook: string | null
  }
  monthly: CostDataRow
  daily: CostDataRow
  alerts: Array<{ type: string; limit: number; current: number; pct?: number; agent_id?: string; user_id?: string }>
  blocked: boolean
  per_agent?: Array<{ agent_id: string; name: string; limit: number; spent: number; blocked: boolean }>
  per_user?: Array<{ user_id: string; name: string; limit: number; spent: number; blocked: boolean }>
  active_reservations?: { count: number; amount_usd: number }
}

export interface CostDataRow {
  start_date?: string
  total_cost_usd: number
  total_calls: number
  total_tokens: number
  by_model: Record<string, { calls: number; tokens: number; cost_usd: number }>
}

export const BUDGET_QUERY = gql`
  query Budget($workspaceId: ID!) {
    budget(workspaceId: $workspaceId) {
      budget {
        monthlyLimitUsd
        dailyLimitUsd
        alertThresholdPct
        hardLimit
        alertWebhook
      }
      monthly {
        totalCostUsd
        totalCalls
        totalTokens
        byModel
        startDate
      }
      daily {
        totalCostUsd
        totalCalls
        totalTokens
        byModel
        startDate
      }
      alerts {
        type
        limit
        current
        pct
        agentId
        userId
      }
      blocked
      perAgent {
        agentId
        name
        limit
        spent
        blocked
      }
      perUser {
        userId
        name
        limit
        spent
        blocked
      }
      activeReservations {
        count
        amountUsd
      }
    }
  }
`

function mapPeriodCosts(
  p: BudgetQuery['budget']['monthly'],
): CostDataRow {
  return {
    total_cost_usd: p.totalCostUsd,
    total_calls: p.totalCalls,
    total_tokens: p.totalTokens,
    by_model: (p.byModel as CostDataRow['by_model'] | null) ?? {},
    start_date: p.startDate ?? undefined,
  }
}

/** Budget settings + spend. REST twin: GET /workspaces/{id}/budget. */
export async function fetchBudget(
  variables: BudgetQueryVariables,
): Promise<BudgetCheckRow> {
  const data = await requestGraphQL<BudgetQuery>(BUDGET_QUERY, variables)
  const b = data.budget
  return {
    budget: {
      monthly_limit_usd: b.budget.monthlyLimitUsd,
      daily_limit_usd: b.budget.dailyLimitUsd,
      alert_threshold_pct: b.budget.alertThresholdPct,
      hard_limit: b.budget.hardLimit,
      alert_webhook: b.budget.alertWebhook,
    },
    monthly: mapPeriodCosts(b.monthly),
    daily: mapPeriodCosts(b.daily),
    alerts: b.alerts.map((a) => ({
      type: a.type,
      limit: a.limit ?? 0,
      current: a.current ?? 0,
      pct: a.pct ?? undefined,
      agent_id: a.agentId ?? undefined,
      user_id: a.userId ?? undefined,
    })),
    blocked: b.blocked,
    per_agent: b.perAgent.map((p) => ({
      agent_id: p.agentId,
      name: p.name,
      limit: p.limit,
      spent: p.spent,
      blocked: p.blocked,
    })),
    per_user: b.perUser.map((p) => ({
      user_id: p.userId,
      name: p.name,
      limit: p.limit,
      spent: p.spent,
      blocked: p.blocked,
    })),
    active_reservations: {
      count: b.activeReservations?.count ?? 0,
      amount_usd: b.activeReservations?.amountUsd ?? 0,
    },
  }
}

export const COST_SUMMARY_QUERY = gql`
  query CostSummary($workspaceId: ID!, $period: String!) {
    costSummary(workspaceId: $workspaceId, period: $period) {
      totalCostUsd
      totalCalls
      totalTokens
      byModel
      startDate
    }
  }
`

/** Spend for one period. REST twin: GET /workspaces/{id}/budget/costs?period=. */
export async function fetchCostSummary(
  variables: CostSummaryQueryVariables,
): Promise<CostDataRow> {
  const data = await requestGraphQL<CostSummaryQuery>(
    COST_SUMMARY_QUERY,
    variables,
  )
  return mapPeriodCosts(data.costSummary)
}

export interface CostBreakdownRow {
  total_cost_usd: number
  total_calls: number
  completed_runs: number
  cost_per_completed_run_usd: number | null
  by_agent: Array<{ agent_id: string; name: string; calls: number; tokens: number; cost_usd: number }>
  by_user: Array<{ user_id: string; name: string; calls: number; tokens: number; cost_usd: number }>
  by_tool: Array<{ label: string; name: string; calls: number; tokens: number; cost_usd: number }>
  by_outcome: Array<{ label: string; name: string; calls: number; tokens: number; cost_usd: number }>
  by_trigger: Array<{ label: string; name: string; calls: number; tokens: number; cost_usd: number }>
}

export const COST_BREAKDOWN_QUERY = gql`
  query CostBreakdown($workspaceId: ID!, $period: String!) {
    costBreakdown(workspaceId: $workspaceId, period: $period) {
      totalCostUsd
      totalCalls
      byAgent {
        agentId
        name
        calls
        tokens
        costUsd
      }
      byUser {
        userId
        name
        calls
        tokens
        costUsd
      }
      completedRuns
      costPerCompletedRunUsd
      byTool {
        label
        name
        calls
        tokens
        costUsd
      }
      byOutcome {
        label
        name
        calls
        tokens
        costUsd
      }
      byTrigger {
        label
        name
        calls
        tokens
        costUsd
      }
    }
  }
`

/** Spend breakdown. REST twin: GET /workspaces/{id}/budget/costs/breakdown?period=. */
export async function fetchCostBreakdown(
  variables: CostBreakdownQueryVariables,
): Promise<CostBreakdownRow> {
  const data = await requestGraphQL<CostBreakdownQuery>(
    COST_BREAKDOWN_QUERY,
    variables,
  )
  const b = data.costBreakdown
  return {
    total_cost_usd: b.totalCostUsd,
    total_calls: b.totalCalls,
    by_agent: b.byAgent.map((r) => ({
      agent_id: r.agentId,
      name: r.name,
      calls: r.calls,
      tokens: r.tokens,
      cost_usd: r.costUsd,
    })),
    by_user: b.byUser.map((r) => ({
      user_id: r.userId,
      name: r.name,
      calls: r.calls,
      tokens: r.tokens,
      cost_usd: r.costUsd,
    })),
    completed_runs: b.completedRuns ?? 0,
    cost_per_completed_run_usd: b.costPerCompletedRunUsd ?? null,
    by_tool: (b.byTool ?? []).map((r) => ({ label: r.label, name: r.name, calls: r.calls, tokens: r.tokens, cost_usd: r.costUsd })),
    by_outcome: (b.byOutcome ?? []).map((r) => ({ label: r.label, name: r.name, calls: r.calls, tokens: r.tokens, cost_usd: r.costUsd })),
    by_trigger: (b.byTrigger ?? []).map((r) => ({ label: r.label, name: r.name, calls: r.calls, tokens: r.tokens, cost_usd: r.costUsd })),
  }
}

export interface ListEvalSuite {
  id: string
  agent_id?: string | null
  name: string
  description?: string | null
  test_cases: TestCase[]
  created_at: string
  updated_at: string
}

export const EVAL_SUITES_QUERY = gql`
  query EvalSuites($workspaceId: ID!) {
    evaluationSuites(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          agentId
          name
          description
          testCases
          createdAt
          updatedAt
        }
      }
    }
  }
`

/** Evaluation suites. REST twin: GET /workspaces/{id}/evaluations/suites. */
export async function fetchEvalSuites(
  variables: EvalSuitesQueryVariables,
): Promise<ListEvalSuite[]> {
  const data = await requestGraphQL<EvalSuitesQuery>(EVAL_SUITES_QUERY, variables)
  return (data.evaluationSuites?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      agent_id: n.agentId ?? null,
      name: n.name,
      description: n.description,
      test_cases: (n.testCases as TestCase[] | null) ?? [],
      created_at: n.createdAt,
      updated_at: n.updatedAt ?? n.createdAt,
    }
  })
}

export interface ListEvalRun {
  id: string
  suite_id: string
  agent_id?: string | null
  model_name?: string | null
  status: string
  results: EvalResult[]
  summary?: {
    total: number
    passed: number
    failed: number
    pass_rate: number
    avg_score: number
    min_score: number
    max_score: number
    total_cost_usd?: number
    total_tokens?: number
  } | null
  created_at: string
  completed_at?: string | null
}

export const EVAL_RUNS_QUERY = gql`
  query EvalRuns($workspaceId: ID!, $suiteId: ID) {
    evaluationRuns(workspaceId: $workspaceId, suiteId: $suiteId, first: 100) {
      edges {
        node {
          id
          suiteId
          agentId
          modelName
          status
          results
          summary
          createdAt
          completedAt
        }
      }
    }
  }
`

/** Evaluation runs. REST twin: GET /workspaces/{id}/evaluations/runs. */
export async function fetchEvalRuns(
  variables: EvalRunsQueryVariables,
): Promise<ListEvalRun[]> {
  const data = await requestGraphQL<EvalRunsQuery>(EVAL_RUNS_QUERY, variables)
  return (data.evaluationRuns?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      suite_id: n.suiteId,
      agent_id: n.agentId,
      model_name: n.modelName,
      status: n.status,
      results: (n.results as EvalResult[] | null) ?? [],
      summary: (n.summary as ListEvalRun['summary']) ?? undefined,
      created_at: n.createdAt,
      completed_at: n.completedAt,
    }
  })
}

export interface ListAbTest {
  id: string
  name: string
  description?: string | null
  prompt_id?: string | null
  status: 'draft' | 'running' | 'completed'
  traffic_split: number
  created_at: string
  updated_at: string
  started_at?: string | null
  completed_at?: string | null
}

export const AB_TESTS_QUERY = gql`
  query AbTests($workspaceId: ID!) {
    abTests(workspaceId: $workspaceId, first: 100) {
      edges {
        node {
          id
          name
          description
          promptId
          status
          trafficSplit
          createdAt
          updatedAt
          startedAt
          completedAt
        }
      }
    }
  }
`

/** A/B tests. REST twin: GET /workspaces/{id}/ab-tests. */
export async function fetchAbTests(
  variables: AbTestsQueryVariables,
): Promise<ListAbTest[]> {
  const data = await requestGraphQL<AbTestsQuery>(AB_TESTS_QUERY, variables)
  return (data.abTests?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      name: n.name,
      description: n.description,
      prompt_id: n.promptId,
      status: n.status as ListAbTest['status'],
      traffic_split: n.trafficSplit,
      created_at: n.createdAt,
      updated_at: n.updatedAt ?? n.createdAt,
      started_at: n.startedAt,
      completed_at: n.completedAt,
    }
  })
}

export interface AbTestResultsRow {
  test_id: string
  variants: Record<
    string,
    {
      variant: {
        id: string
        test_id: string
        name: string
        content?: string | null
        is_control: boolean
        created_at: string
      }
      total_runs: number
      avg_score?: number | null
      min_score?: number | null
      max_score?: number | null
      avg_latency_ms?: number | null
      avg_tokens?: number | null
      positive_feedback: number
      negative_feedback: number
    }
  >
  winner?: string | null
}

export const AB_TEST_RESULTS_QUERY = gql`
  query AbTestResults($workspaceId: ID!, $testId: ID!) {
    abTestResults(workspaceId: $workspaceId, testId: $testId) {
      testId
      winner
      variants {
        variant {
          id
          testId
          name
          content
          isControl
          createdAt
        }
        totalRuns
        avgScore
        minScore
        maxScore
        avgLatencyMs
        avgTokens
        positiveFeedback
        negativeFeedback
      }
    }
  }
`

/** A/B test results. REST twin: GET /workspaces/{id}/ab-tests/{id}/results. */
export async function fetchAbTestResults(
  variables: AbTestResultsQueryVariables,
): Promise<AbTestResultsRow> {
  const data = await requestGraphQL<AbTestResultsQuery>(
    AB_TEST_RESULTS_QUERY,
    variables,
  )
  const r = data.abTestResults
  const variants: AbTestResultsRow['variants'] = {}
  for (const v of r.variants) {
    variants[v.variant.id] = {
      variant: {
        id: v.variant.id,
        test_id: v.variant.testId,
        name: v.variant.name,
        content: v.variant.content,
        is_control: v.variant.isControl,
        created_at: v.variant.createdAt,
      },
      total_runs: v.totalRuns,
      avg_score: v.avgScore,
      min_score: v.minScore,
      max_score: v.maxScore,
      avg_latency_ms: v.avgLatencyMs,
      avg_tokens: v.avgTokens,
      positive_feedback: v.positiveFeedback,
      negative_feedback: v.negativeFeedback,
    }
  }
  return { test_id: r.testId, variants, winner: r.winner }
}

export interface ListMyInvite {
  id: string
  workspace_id: string
  workspace_name?: string | null
  email: string
  role: string
  invited_by_name?: string | null
  expires_at?: string | null
  created_at: string
}

export const MY_INVITES_QUERY = gql`
  query MyInvites {
    myInvites(first: 100) {
      edges {
        node {
          id
          workspaceId
          workspaceName
          email
          role
          inviterName
          expiresAt
          createdAt
        }
      }
    }
  }
`

/** Invites for the signed-in user. REST twin: GET /invites/mine. */
export async function fetchMyInvites(): Promise<ListMyInvite[]> {
  const data = await requestGraphQL<MyInvitesQuery>(MY_INVITES_QUERY)
  return (data.myInvites?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      workspace_id: n.workspaceId,
      workspace_name: n.workspaceName,
      email: n.email,
      role: n.role,
      invited_by_name: n.inviterName,
      expires_at: n.expiresAt,
      created_at: n.createdAt,
    }
  })
}

/* ─── Canvas runs (C6, plan 8.2) ───────────────────────────── */

export interface CanvasRun {
  id: string
  status: string
  is_test: boolean
  total_tokens?: number | null
  total_cost_usd?: number | null
  started_at?: string | null
  completed_at?: string | null
}

export const CANVAS_RUNS_QUERY = gql`
  query CanvasRuns($workspaceId: ID!, $workflowId: ID!, $isTest: Boolean) {
    workflowExecutions(
      workspaceId: $workspaceId
      workflowId: $workflowId
      first: 50
      isTest: $isTest
    ) {
      edges {
        node {
          id
          status
          isTest
          totalTokens
          totalCostUsd
          startedAt
          completedAt
        }
      }
    }
  }
`

/** Runs of one workflow for the canvas run list. REST twin: GET .../workflows/{id}/executions. */
export async function fetchCanvasRuns(
  variables: CanvasRunsQueryVariables,
): Promise<CanvasRun[]> {
  const data = await requestGraphQL<CanvasRunsQuery>(CANVAS_RUNS_QUERY, variables)
  return (data.workflowExecutions?.edges ?? []).map((e) => {
    const n = e.node
    return {
      id: n.id,
      // GraphQL statuses are SCREAMING_CASE enums; the canvas speaks
      // the REST lowercase form everywhere else.
      status: n.status.toLowerCase(),
      is_test: n.isTest,
      total_tokens: n.totalTokens ?? undefined,
      total_cost_usd: n.totalCostUsd ?? undefined,
      started_at: n.startedAt ?? undefined,
      completed_at: n.completedAt ?? undefined,
    }
  })
}

export interface CanvasExecutionNode {
  id: string
  node_id: string
  node_type: string
  node_name?: string | null
  status: string
  input_data?: unknown
  output_data?: unknown
  error_message?: string | null
  started_at?: string | null
  completed_at?: string | null
  duration_ms?: number | null
  model_provider?: string | null
  model_name?: string | null
  prompt_tokens?: number | null
  completion_tokens?: number | null
  cost_usd?: number | null
}

export interface CanvasExecution extends CanvasRun {
  rerun_of?: string | null
  from_node?: string | null
  input_data?: unknown
  nodes: CanvasExecutionNode[]
}

export const CANVAS_EXECUTION_QUERY = gql`
  query CanvasExecution(
    $workspaceId: ID!
    $workflowId: ID!
    $executionId: ID!
  ) {
    workflowExecution(
      workspaceId: $workspaceId
      workflowId: $workflowId
      executionId: $executionId
    ) {
      id
      status
      isTest
      rerunOf
      fromNode
      inputData
      totalTokens
      totalCostUsd
      startedAt
      completedAt
      nodes {
        id
        nodeId
        nodeType
        nodeName
        status
        inputData
        outputData
        errorMessage
        startedAt
        completedAt
        durationMs
        modelProvider
        modelName
        promptTokens
        completionTokens
        costUsd
      }
    }
  }
`

/** One run with its per-node trace for the canvas live view. Polls every 2s while running (C7). */
export async function fetchCanvasExecution(
  variables: CanvasExecutionQueryVariables,
): Promise<CanvasExecution> {
  const data = await requestGraphQL<CanvasExecutionQuery>(
    CANVAS_EXECUTION_QUERY,
    variables,
  )
  const n = data.workflowExecution
  return {
    id: n.id,
    // GraphQL statuses are SCREAMING_CASE enums; the canvas speaks
    // the REST lowercase form everywhere else.
    status: n.status.toLowerCase(),
    is_test: n.isTest,
    rerun_of: n.rerunOf ?? undefined,
    from_node: n.fromNode ?? undefined,
    input_data: n.inputData,
    total_tokens: n.totalTokens ?? undefined,
    total_cost_usd: n.totalCostUsd ?? undefined,
    started_at: n.startedAt ?? undefined,
    completed_at: n.completedAt ?? undefined,
    nodes: (n.nodes ?? []).map((node) => ({
      id: node.id,
      node_id: node.nodeId,
      node_type: node.nodeType,
      node_name: node.nodeName ?? undefined,
      status: node.status.toLowerCase(),
      input_data: node.inputData,
      output_data: node.outputData,
      error_message: node.errorMessage ?? undefined,
      started_at: node.startedAt ?? undefined,
      completed_at: node.completedAt ?? undefined,
      duration_ms: node.durationMs ?? undefined,
      model_provider: node.modelProvider ?? undefined,
      model_name: node.modelName ?? undefined,
      prompt_tokens: node.promptTokens ?? undefined,
      completion_tokens: node.completionTokens ?? undefined,
      cost_usd: node.costUsd ?? undefined,
    })),
  }
}

export const CANVAS_TRACE_QUERY = gql`
  query CanvasTrace($executionId: ID!) {
    executionTrace(executionId: $executionId) {
      executionId
      kind
      workspaceId
      execution
      graph
      totals {
        ledgerTokens
        ledgerCostUsd
        graphTokens
        graphCostUsd
        runTokens
        runCostUsd
        tokens
        costUsd
        totalsAgree
      }
    }
  }
`

/** Full trace of a run, opened from the canvas. REST twin: GET .../executions/{eid}/trace. */
export async function fetchCanvasTrace(
  variables: CanvasTraceQueryVariables,
): Promise<CanvasTraceQuery['executionTrace']> {
  const data = await requestGraphQL<CanvasTraceQuery>(CANVAS_TRACE_QUERY, variables)
  return data.executionTrace
}

export const EXECUTE_CANVAS_WORKFLOW_MUTATION = gql`
  mutation ExecuteCanvasWorkflow(
    $workspaceId: ID!
    $id: ID!
    $inputData: JSON
    $isTest: Boolean = false
    $deliverForReal: Boolean = false
    $deliverEmailTo: String = null
  ) {
    executeWorkflow(
      workspaceId: $workspaceId
      id: $id
      inputData: $inputData
      isTest: $isTest
      deliverForReal: $deliverForReal
      deliverEmailTo: $deliverEmailTo
    ) {
      id
      status
      isTest
      totalTokens
      totalCostUsd
    }
  }
`

/** Run a workflow from the canvas. REST twin: POST .../workflows/{id}/execute. */
export async function executeCanvasWorkflow(
  variables: ExecuteCanvasWorkflowMutationVariables,
): Promise<ExecuteCanvasWorkflowMutation['executeWorkflow']> {
  const data = await requestGraphQL<ExecuteCanvasWorkflowMutation>(
    EXECUTE_CANVAS_WORKFLOW_MUTATION,
    variables,
  )
  return data.executeWorkflow
}

export const START_CANVAS_WORKFLOW_MUTATION = gql`
  mutation StartCanvasWorkflow($workspaceId: ID!, $id: ID!) {
    startWorkflowExecution(workspaceId: $workspaceId, id: $id) {
      id
      status
    }
  }
`

/**
 * Start a pending execution, which schedules the engine run in the
 * background (autoRun defaults true). executeWorkflow only creates
 * the PENDING row, so a canvas Run is execute + start; without this
 * the run sits pending forever. REST twin:
 * POST .../workflows/{id}/executions/{eid}/start.
 */
export async function startCanvasWorkflow(
  variables: StartCanvasWorkflowMutationVariables,
): Promise<StartCanvasWorkflowMutation['startWorkflowExecution']> {
  const data = await requestGraphQL<StartCanvasWorkflowMutation>(
    START_CANVAS_WORKFLOW_MUTATION,
    variables,
  )
  return data.startWorkflowExecution
}

export const RUN_CANVAS_SINGLE_NODE_MUTATION = gql`
  mutation RunCanvasSingleNode(
    $workspaceId: ID!
    $workflowId: ID!
    $executionId: ID!
    $nodeId: String!
    $inputOverride: JSON
  ) {
    runSingleNode(
      workspaceId: $workspaceId
      workflowId: $workflowId
      executionId: $executionId
      nodeId: $nodeId
      inputOverride: $inputOverride
    ) {
      id
      status
      isTest
      rerunOf
      fromNode
    }
  }
`

/** Re-run one node of a finished run from the canvas. REST twin: POST .../workflows/{id}/executions/{eid}/nodes/{nid}/rerun. */
export async function runCanvasSingleNode(
  variables: RunCanvasSingleNodeMutationVariables,
): Promise<RunCanvasSingleNodeMutation['runSingleNode']> {
  const data = await requestGraphQL<RunCanvasSingleNodeMutation>(
    RUN_CANVAS_SINGLE_NODE_MUTATION,
    variables,
  )
  return data.runSingleNode
}
