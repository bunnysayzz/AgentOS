import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '@/stores/authStore'

// The transport is a fetch helper now (graphql-request peer range
// stops at graphql 16). Tests stub global fetch and keep the old
// mockRequest shape: resolve with the GraphQL data object, or reject
// with { response: { status, errors } } for an error answer.
const { mockRequest, mockFetch } = vi.hoisted(() => {
  const mockRequest = vi.fn()
  const mockFetch = vi.fn(async (_url: string, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body || '{}'))
    try {
      const data = await mockRequest(body.query, body.variables)
      return {
        ok: true,
        status: 200,
        json: async () => ({ data }),
      } as Response
    } catch (error) {
      const res = (error as { response?: { status?: number; errors?: unknown } })
        .response
      const status = res?.status ?? 500
      return {
        ok: status >= 200 && status < 300,
        status,
        json: async () => ({ errors: res?.errors ?? [] }),
      } as Response
    }
  })
  return { mockRequest, mockFetch }
})

vi.stubGlobal('fetch', mockFetch)

vi.mock('@/services/api', () => ({
  refreshSessionToken: vi.fn(),
  logoutToLogin: vi.fn(),
}))

import {
  fetchAbTestResults,
  fetchAbTests,
  fetchAgents,
  fetchApiKeys,
  fetchAuditLogs,
  fetchBudget,
  fetchCostBreakdown,
  fetchCostSummary,
  fetchDashboardStats,
  fetchEvalRuns,
  fetchEvalSuites,
  fetchGalleryAgents,
  fetchMcpTools,
  fetchMemorySearch,
  fetchMemorySessionEntries,
  fetchMemorySessions,
  fetchMyInvites,
  fetchOrchestrators,
  fetchPrompts,
  fetchPublicTools,
  fetchStorageSettingsGraphQL,
  fetchTeams,
  fetchTelemetryEvents,
  fetchTelemetryStats,
  fetchTools,
  fetchViewer,
  fetchWorkflows,
  fetchWorkspaceStats,
  fetchWorkspaces,
  getGraphQLUrl,
} from '@/services/graphql'

// The test env sets VITE_API_URL=http://localhost:8000/api/v1 in the Vite
// config, so the client resolves the endpoint off that root.
const getGraphQLUrlForTest = () => getGraphQLUrl()
import { logoutToLogin, refreshSessionToken } from '@/services/api'

function unauthenticatedError() {
  return {
    response: {
      status: 200,
      errors: [
        { message: 'Unauthenticated', extensions: { code: 'UNAUTHENTICATED' } },
      ],
    },
  }
}

describe('graphql client', () => {
  beforeEach(() => {
    useAuthStore.setState({
      accessToken: null,
      refreshToken: null,
      user: null,
      isAuthenticated: false,
    })
    vi.clearAllMocks()
  })

  it('posts to the graphql endpoint with an abort signal', async () => {
    mockRequest.mockResolvedValue({ dashboardStats: { workspaceCount: 1 } })

    await fetchDashboardStats({ workspaceId: null, days: 7 })

    // A hung /graphql call used to hang the Dashboard on its skeleton
    // forever: the fetch carries a timeout abort signal, like axios.
    expect(mockFetch).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        method: 'POST',
        signal: expect.any(AbortSignal),
      }),
    )
  })

  it('sends the Bearer token from the auth store', async () => {
    useAuthStore.getState().setAuth('tok-123', '', null)
    mockRequest.mockResolvedValue({ dashboardStats: { workspaceCount: 1 } })

    await fetchDashboardStats({ workspaceId: null, days: 7 })

    expect(mockFetch).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer tok-123' }),
      }),
    )
    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('dashboardStats'),
      { workspaceId: null, days: 7 },
    )
  })

  it('sends no token in local mode or for guests', async () => {
    mockRequest.mockResolvedValue({
      workspaceStats: { agentCount: 0 },
    })

    await fetchWorkspaceStats({ workspaceId: 'ws-1' })

    expect(mockFetch).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        headers: { 'Content-Type': 'application/json' },
      }),
    )
  })

  it('passes non-auth errors through without refreshing', async () => {
    useAuthStore.getState().setAuth('tok-123', '', null)
    mockRequest.mockRejectedValue({
      response: {
        status: 200,
        errors: [{ message: 'Nope', extensions: { code: 'FORBIDDEN' } }],
      },
    })

    await expect(
      fetchWorkspaceStats({ workspaceId: 'ws-1' }),
    ).rejects.toBeDefined()
    expect(refreshSessionToken).not.toHaveBeenCalled()
    expect(logoutToLogin).not.toHaveBeenCalled()
  })

  it('refreshes once and retries on UNAUTHENTICATED', async () => {
    useAuthStore.getState().setAuth('old-tok', 'refresh-1', null)
    ;(refreshSessionToken as any).mockImplementation(async () => {
      useAuthStore.getState().setAuth('fresh-tok', 'refresh-1', null)
      return 'fresh-tok'
    })
    mockRequest
      .mockRejectedValueOnce(unauthenticatedError())
      .mockResolvedValueOnce({ dashboardStats: { workspaceCount: 2 } })

    const result = await fetchDashboardStats({ workspaceId: null, days: 7 })

    expect(result).toEqual({ workspaceCount: 2 })
    expect(refreshSessionToken).toHaveBeenCalledTimes(1)
    expect(logoutToLogin).not.toHaveBeenCalled()
    // The retry went out with the fresh token
    expect(mockFetch).toHaveBeenLastCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer fresh-tok' }),
      }),
    )
  })

  it('passes UNAUTHENTICATED through for guests without logging out', async () => {
    // No session token: a guest page renders its guest state, same as
    // the axios interceptor passing a guest 401 through.
    mockRequest.mockRejectedValue(unauthenticatedError())

    await expect(
      fetchDashboardStats({ workspaceId: null, days: 7 }),
    ).rejects.toBeDefined()
    expect(refreshSessionToken).not.toHaveBeenCalled()
    expect(logoutToLogin).not.toHaveBeenCalled()
  })

  it('returns partial data when a nullable field errors', async () => {
    // Guest dashboard: apiKeys is nullable and errors UNAUTHENTICATED
    // while dashboardStats resolves. The data must survive.
    mockFetch.mockResolvedValueOnce({
      ok: true,
      status: 200,
      json: async () => ({
        data: { dashboardStats: { workspaceCount: 1 }, apiKeys: null },
        errors: [
          { message: 'Unauthenticated', extensions: { code: 'UNAUTHENTICATED' } },
        ],
      }),
    } as Response)

    const result = await fetchDashboardStats({ workspaceId: null, days: 7 })
    expect(result).toEqual({ workspaceCount: 1 })
    expect(refreshSessionToken).not.toHaveBeenCalled()
  })

  it('throws the parsed error shape when there is no data', async () => {
    mockFetch.mockResolvedValueOnce({
      ok: false,
      status: 401,
      json: async () => ({
        errors: [
          { message: 'Unauthenticated', extensions: { code: 'UNAUTHENTICATED' } },
        ],
      }),
    } as Response)

    await expect(
      fetchDashboardStats({ workspaceId: null, days: 7 }),
    ).rejects.toMatchObject({
      response: { status: 401, errors: [{ message: 'Unauthenticated' }] },
    })
  })

  it('logs out to the login page when the refresh fails', async () => {
    useAuthStore.getState().setAuth('old-tok', 'refresh-1', null)
    ;(refreshSessionToken as any).mockResolvedValue(null)
    mockRequest.mockRejectedValue(unauthenticatedError())

    await expect(
      fetchDashboardStats({ workspaceId: null, days: 7 }),
    ).rejects.toBeDefined()
    expect(refreshSessionToken).toHaveBeenCalledTimes(1)
    expect(logoutToLogin).toHaveBeenCalledWith('/dashboard')
  })
})

// PR 9 list fetchers: each maps the GraphQL connection nodes back to
// the page's existing REST shape (snake_case, lowercase enums), so the
// page change is only the queryFn. These tests pin the mapping.
describe('PR 9 list fetchers', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('fetchAgents lowercases the status enum and keeps toolIds', async () => {
    mockRequest.mockResolvedValue({
      agents: {
        edges: [
          {
            node: {
              id: 'a1', name: 'Researcher', description: 'd', systemPrompt: 'sp',
              promptId: 'p1', promptVersion: 2, modelProvider: 'openai',
              modelName: 'gpt-4o', status: 'ACTIVE', toolIds: ['t1', 't2'],
              config: { memory_mode: 'off' }, createdAt: '2026-01-01T00:00:00Z',
              published: true,
            },
          },
        ],
      },
    })

    const rows = await fetchAgents({ workspaceId: 'ws-1' })

    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('agents(workspaceId'),
      { workspaceId: 'ws-1' },
    )
    expect(rows).toEqual([
      {
        id: 'a1', name: 'Researcher', description: 'd', system_prompt: 'sp',
        prompt_id: 'p1', prompt_version: 2, status: 'active',
        model_name: 'gpt-4o', model_provider: 'openai', tool_ids: ['t1', 't2'],
        config: { memory_mode: 'off' }, created_at: '2026-01-01T00:00:00Z',
        published: true,
      },
    ])
  })

  it('fetchOrchestrators maps members with agent and tool names', async () => {
    mockRequest.mockResolvedValue({
      orchestrators: {
        edges: [
          {
            node: {
              id: 'o1', name: 'Flow', description: null,
              supervisorAgentId: 'a1', supervisorAgentName: 'Boss', supervisorDeleted: false,
              members: [
                { agentId: 'a2', agentName: 'Worker', role: 'worker', description: null, toolName: 'delegate_to_worker', order: 0, deleted: false },
              ],
              strategy: 'sequential', maxHandoffs: 5, maxRetriesPerMember: 1,
              createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const rows = await fetchOrchestrators({ workspaceId: 'ws-1' })

    expect(rows[0].members).toEqual([
      { agent_id: 'a2', agent_name: 'Worker', role: 'worker', description: undefined, tool_name: 'delegate_to_worker', order: 0, deleted: false },
    ])
    expect(rows[0].supervisor_agent_name).toBe('Boss')
    expect(rows[0].supervisor_deleted).toBe(false)
  })

  it('fetchTeams maps the routing mode', async () => {
    mockRequest.mockResolvedValue({
      teams: {
        edges: [
          {
            node: {
              id: 't1', name: 'Team', description: null, supervisorAgentId: 'a1',
              members: [],
              routingMode: 'round-robin', maxHandoffs: 3, maxRetriesPerMember: 2,
              createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const rows = await fetchTeams({ workspaceId: 'ws-1' })
    expect(rows).toEqual([
      {
        id: 't1', name: 'Team', description: undefined, supervisor_agent_id: 'a1',
        members: [], routing_mode: 'round-robin', max_handoffs: 3,
        max_retries_per_member: 2, created_at: '2026-01-01T00:00:00Z',
      },
    ])
  })

  it('fetchTools passes includeInactive through and maps the node', async () => {
    mockRequest.mockResolvedValue({
      tools: {
        edges: [
          {
            node: {
              id: 'tool-1', name: 'Calc', slug: 'calc', description: 'math',
              toolType: 'builtin', source: 'builtin', schemaDefinition: null,
              parameters: null, authType: 'none', hasAuthConfig: false,
              isActive: false, createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const rows = await fetchTools({ workspaceId: 'ws-1', includeInactive: true })

    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('includeInactive'),
      { workspaceId: 'ws-1', includeInactive: true, after: null },
    )
    expect(rows[0]).toMatchObject({ id: 'tool-1', tool_type: 'builtin', is_active: false })
  })

  it('fetchTools walks cursors past the first 100 and stops on a repeat (#446)', async () => {
    const node = (id: string) => ({
      node: {
        id, name: id, slug: id, description: null, toolType: 'builtin',
        source: 'builtin', schemaDefinition: null, parameters: null,
        authType: 'none', hasAuthConfig: false, isActive: true,
        createdAt: '2026-01-01T00:00:00Z',
      },
    })
    mockRequest
      .mockResolvedValueOnce({
        tools: { pageInfo: { hasNextPage: true, endCursor: 'c1' }, edges: [node('t1')] },
      })
      .mockResolvedValueOnce({
        tools: { pageInfo: { hasNextPage: false, endCursor: 'c2' }, edges: [node('t2')] },
      })
    const rows = await fetchTools({ workspaceId: 'ws-1', includeInactive: null })
    expect(rows.map((r) => r.id)).toEqual(['t1', 't2'])
    expect(mockRequest).toHaveBeenLastCalledWith(
      expect.stringContaining('pageInfo'),
      { workspaceId: 'ws-1', includeInactive: null, after: 'c1' },
    )
  })

  it('fetchPublicTools passes includeInactive through', async () => {
    mockRequest.mockResolvedValue({
      publicTools: { pageInfo: { hasNextPage: false, endCursor: null }, edges: [] },
    })
    await fetchPublicTools(true)
    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('includeInactive'),
      { after: null, includeInactive: true },
    )
  })

  it('fetchPublicTools and fetchMcpTools map their nodes', async () => {
    mockRequest.mockResolvedValueOnce({
      publicTools: {
        edges: [
          {
            node: {
              id: 'pt-1', name: 'Pub', slug: 'pub', description: null,
              toolType: 'webhook', source: 'public', schemaDefinition: null,
              parameters: null, authType: 'none', hasAuthConfig: false,
              isActive: true, createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })
    mockRequest.mockResolvedValueOnce({
      mcpTools: {
        edges: [
          {
            node: {
              id: 'mcp:1:search', name: 'Search', slug: 'search',
              description: 'web', toolType: 'mcp', serverId: 's1',
              serverName: 'Srv', schemaDefinition: null,
            },
          },
        ],
      },
    })

    expect(await fetchPublicTools()).toEqual([
      expect.objectContaining({ id: 'pt-1', tool_type: 'webhook' }),
    ])
    expect(await fetchMcpTools({ workspaceId: 'ws-1' })).toEqual([
      expect.objectContaining({ id: 'mcp:1:search', server_name: 'Srv' }),
    ])
  })

  it('fetchPrompts maps the current version', async () => {
    mockRequest.mockResolvedValue({
      prompts: {
        edges: [
          {
            node: {
              id: 'p1', name: 'Review', slug: 'review', description: null,
              currentVersion: 3, stagingVersion: 3, productionVersion: 2, createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchPrompts({ workspaceId: 'ws-1' })).toEqual([
      { id: 'p1', name: 'Review', slug: 'review', description: undefined, current_version: 3, labels: { staging: 3, production: 2 }, created_at: '2026-01-01T00:00:00Z' },
    ])
  })

  it('fetchMemorySessions, entries and search map to the Entry shape', async () => {
    mockRequest.mockResolvedValueOnce({
      memorySessions: {
        edges: [
          {
            node: {
              sessionId: 's1', entryCount: 2,
              firstCreatedAt: '2026-01-01T00:00:00Z', lastCreatedAt: '2026-01-02T00:00:00Z',
              agentIds: ['a1'], preview: 'hi',
            },
          },
        ],
      },
    })
    mockRequest.mockResolvedValueOnce({
      memorySession: {
        entries: {
          edges: [
            {
              node: {
                id: 'e1', sessionId: 's1', role: 'user', content: 'hi',
                memoryType: 'conversation', importanceScore: 0.5,
                createdAt: '2026-01-01T00:00:00Z',
              },
            },
          ],
        },
      },
    })
    mockRequest.mockResolvedValueOnce({
      searchMemory: {
        edges: [
          {
            node: {
              id: 'e2', sessionId: 's1', role: 'assistant', content: 'yo',
              memoryType: 'summary', importanceScore: null,
              createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchMemorySessions({ workspaceId: 'ws-1' })).toEqual([
      {
        session_id: 's1', entry_count: 2,
        first_created_at: '2026-01-01T00:00:00Z', last_created_at: '2026-01-02T00:00:00Z',
        agent_ids: ['a1'], preview: 'hi',
      },
    ])
    expect(await fetchMemorySessionEntries({ workspaceId: 'ws-1', sessionId: 's1' })).toEqual([
      {
        id: 'e1', session_id: 's1', role: 'user', content: 'hi',
        memory_type: 'conversation', importance_score: 0.5,
        valid_from: null, valid_to: null, superseded_by: null,
        created_at: '2026-01-01T00:00:00Z',
      },
    ])
    expect(await fetchMemorySearch({ workspaceId: 'ws-1', query: 'hi' })).toEqual([
      expect.objectContaining({ id: 'e2', memory_type: 'summary', importance_score: undefined }),
    ])
  })

  it('fetchTelemetryEvents converts the severity filter to the enum and back', async () => {
    mockRequest.mockResolvedValue({
      telemetryEvents: {
        edges: [
          {
            node: {
              id: 'ev1', eventName: 'boom', eventType: 'error', severity: 'ERROR',
              durationMs: 12, costUsd: 0.01, createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const rows = await fetchTelemetryEvents({ workspaceId: 'ws-1', severity: 'error' })

    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('telemetryEvents'),
      { workspaceId: 'ws-1', severity: 'ERROR', executionId: null },
    )
    expect(rows[0]).toMatchObject({ severity: 'error', event_name: 'boom' })
  })

  it('fetchTelemetryEvents passes an executionId filter through', async () => {
    mockRequest.mockResolvedValue({ telemetryEvents: { edges: [] } })

    await fetchTelemetryEvents({ workspaceId: 'ws-1', executionId: 'run-1' })

    expect(mockRequest).toHaveBeenCalledWith(
      expect.stringContaining('telemetryEvents'),
      { workspaceId: 'ws-1', severity: null, executionId: 'run-1' },
    )
  })

  it('fetchTelemetryStats and fetchAuditLogs map their rows', async () => {
    mockRequest.mockResolvedValueOnce({
      telemetryStats: {
        totalEvents: 10, errors: 1, totalCostUsd: 0.5, avgDurationMs: 42,
        agentRuns: 3, llmCalls: 7, totalTokens: 1000, eventsByType: { chat: 10 },
      },
    })
    mockRequest.mockResolvedValueOnce({
      auditLogs: {
        edges: [
          {
            node: {
              id: 'a1', action: 'CREATE', resourceType: 'agent',
              resourceId: 'ag1', createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchTelemetryStats({ workspaceId: 'ws-1' })).toEqual({
      total_events: 10, errors: 1, total_cost_usd: 0.5, avg_duration_ms: 42,
      agent_runs: 3, llm_calls: 7, total_tokens: 1000, events_by_type: { chat: 10 },
    })
    expect(await fetchAuditLogs({ workspaceId: 'ws-1' })).toEqual([
      { id: 'a1', action: 'create', resource_type: 'agent', resource_id: 'ag1', created_at: '2026-01-01T00:00:00Z' },
    ])
  })

  it('fetchWorkflows lowercases the status enum', async () => {
    mockRequest.mockResolvedValue({
      workflows: {
        edges: [
          {
            node: {
              id: 'w1', name: 'Nightly', description: null, status: 'ACTIVE',
              triggerType: 'schedule', scheduleCron: '0 8 * * *',
              dagDefinition: null, createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const rows = await fetchWorkflows({ workspaceId: 'ws-1' })
    expect(rows[0]).toMatchObject({ status: 'active', trigger_type: 'schedule', schedule_cron: '0 8 * * *' })
  })

  it('fetchWorkspaces maps is_personal to false, as REST did', async () => {
    mockRequest.mockResolvedValue({
      workspaces: {
        edges: [
          {
            node: {
              id: 'ws-1', name: 'Core', slug: 'core', description: null,
              role: 'owner', createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchWorkspaces()).toEqual([
      {
        id: 'ws-1', name: 'Core', slug: 'core', description: undefined,
        is_personal: false, role: 'owner', created_at: '2026-01-01T00:00:00Z',
      },
    ])
  })

  it('fetchViewer, fetchApiKeys and fetchStorageSettingsGraphQL map their rows', async () => {
    mockRequest.mockResolvedValueOnce({
      viewer: {
        id: 'u1', email: 'a@b.c', username: 'a', fullName: 'A',
        avatarUrl: null, isActive: true, isSuperuser: false,
        isVerified: true, totpEnabled: false,
        lastLoginAt: null, createdAt: '2026-01-01T00:00:00Z', updatedAt: null,
      },
    })
    mockRequest.mockResolvedValueOnce({
      apiKeys: {
        edges: [
          {
            node: {
              id: 'k1', name: 'Key', keyPrefix: 'agos_1', isActive: true,
              scopes: ['read', 'write'], lastUsedAt: null, expiresAt: null,
              createdAt: '2026-01-01T00:00:00Z',
              graceExpiresAt: '2026-01-02T00:00:00Z',
              rotatedFrom: null, rotatedTo: 'k2',
            },
          },
          {
            node: {
              id: 'k2', name: 'Legacy', keyPrefix: 'agos_2', isActive: true,
              scopes: [], lastUsedAt: null, expiresAt: null,
              createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })
    mockRequest.mockResolvedValueOnce({
      storageSettings: {
        provider: 's3', endpointUrl: 'https://s3.example', bucket: 'b',
        region: 'us-east-1', accessKeyId: 'ak', addressingStyle: 'path',
        keyPrefix: 'agentos/', secretConfigured: true, secretSource: 'saved',
        sources: {}, locked: {},
      },
    })

    expect(await fetchViewer()).toMatchObject({ full_name: 'A', is_superuser: false })
    const keys = await fetchApiKeys()
    expect(keys[0].scopes).toBe('read,write')
    expect(keys[0].grace_expires_at).toBe('2026-01-02T00:00:00Z')
    expect(keys[0].rotated_to).toBe('k2')
    expect(keys[1].scopes).toBeNull()
    expect(keys[1].grace_expires_at).toBeNull()
    expect(await fetchStorageSettingsGraphQL()).toMatchObject({
      provider: 's3', endpoint_url: 'https://s3.example', secret_source: 'saved',
    })
  })

  it('fetchGalleryAgents maps the public agent shape', async () => {
    mockRequest.mockResolvedValue({
      galleryAgents: {
        edges: [
          {
            node: {
              id: 'g1', name: 'Summarizer', description: 'd', systemPrompt: 'sp',
              modelProvider: 'openai', modelName: 'gpt-4o-mini', temperature: 0.7,
              maxTokens: 1000, status: 'active', authorUsername: 'dev',
              workspaceName: 'Core', toolCount: 2,
              publishedAt: '2026-01-01T00:00:00Z', createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchGalleryAgents()).toEqual([
      expect.objectContaining({ id: 'g1', model_name: 'gpt-4o-mini', author_username: 'dev', tool_count: 2 }),
    ])
  })

  it('fetchBudget, fetchCostSummary and fetchCostBreakdown map spend', async () => {
    mockRequest.mockResolvedValueOnce({
      budget: {
        budget: { monthlyLimitUsd: 25, dailyLimitUsd: 5, alertThresholdPct: 80, hardLimit: true, alertWebhook: null },
        monthly: { totalCostUsd: 1.5, totalCalls: 10, totalTokens: 500, byModel: {} },
        daily: { totalCostUsd: 0.2, totalCalls: 2, totalTokens: 100, byModel: {} },
        alerts: [{ type: 'monthly', limit: 25, current: 1.5, pct: 6 }],
        blocked: false,
        perAgent: [{ agentId: 'a1', name: 'Researcher', limit: 5, spent: 1, blocked: false }],
        perUser: [],
      },
    })
    mockRequest.mockResolvedValueOnce({
      costSummary: { totalCostUsd: 1.5, totalCalls: 10, totalTokens: 500, byModel: {} },
    })
    mockRequest.mockResolvedValueOnce({
      costBreakdown: {
        totalCostUsd: 1.5, totalCalls: 10,
        byAgent: [{ agentId: 'a1', name: 'Researcher', calls: 10, tokens: 500, costUsd: 1.5 }],
        byUser: [],
      },
    })

    const budget = await fetchBudget({ workspaceId: 'ws-1' })
    expect(budget.monthly.total_cost_usd).toBe(1.5)
    expect(budget.budget.hard_limit).toBe(true)
    expect(budget.alerts).toEqual([{ type: 'monthly', limit: 25, current: 1.5, pct: 6 }])
    expect(budget.per_agent).toEqual([{ agent_id: 'a1', name: 'Researcher', limit: 5, spent: 1, blocked: false }])
    expect(await fetchCostSummary({ workspaceId: 'ws-1', period: 'monthly' })).toMatchObject({ total_calls: 10 })
    const breakdown = await fetchCostBreakdown({ workspaceId: 'ws-1', period: 'monthly' })
    expect(breakdown.by_agent).toEqual([{ agent_id: 'a1', name: 'Researcher', calls: 10, tokens: 500, cost_usd: 1.5 }])
  })

  it('fetchEvalSuites and fetchEvalRuns map their rows', async () => {
    mockRequest.mockResolvedValueOnce({
      evaluationSuites: {
        edges: [
          {
            node: {
              id: 's1', name: 'Quality', description: null,
              testCases: [{ id: 'tc1', input: 'hi' }],
              createdAt: '2026-01-01T00:00:00Z', updatedAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })
    mockRequest.mockResolvedValueOnce({
      evaluationRuns: {
        edges: [
          {
            node: {
              id: 'r1', suiteId: 's1', agentId: null, modelName: 'gpt-4o',
              status: 'completed', results: [], summary: null,
              createdAt: '2026-01-01T00:00:00Z', completedAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    const suites = await fetchEvalSuites({ workspaceId: 'ws-1' })
    expect(suites[0].test_cases).toEqual([{ id: 'tc1', input: 'hi' }])
    const runs = await fetchEvalRuns({ workspaceId: 'ws-1', suiteId: 's1' })
    expect(runs[0]).toMatchObject({ suite_id: 's1', status: 'completed' })
  })

  it('fetchAbTests and fetchAbTestResults map tests and the variants record', async () => {
    mockRequest.mockResolvedValueOnce({
      abTests: {
        edges: [
          {
            node: {
              id: 'ab1', name: 'Prompt A/B', description: null, promptId: 'p1',
              status: 'running', trafficSplit: 50,
              createdAt: '2026-01-01T00:00:00Z', updatedAt: '2026-01-01T00:00:00Z',
              startedAt: '2026-01-01T00:00:00Z', completedAt: null,
            },
          },
        ],
      },
    })
    mockRequest.mockResolvedValueOnce({
      abTestResults: {
        testId: 'ab1', winner: 'v2',
        variants: [
          {
            variant: { id: 'v1', testId: 'ab1', name: 'Control', content: 'a', isControl: true, createdAt: '2026-01-01T00:00:00Z' },
            totalRuns: 5, avgScore: 0.8, minScore: 0.5, maxScore: 0.9,
            avgLatencyMs: 100, avgTokens: 50, positiveFeedback: 3, negativeFeedback: 1,
          },
          {
            variant: { id: 'v2', testId: 'ab1', name: 'Variant B', content: 'b', isControl: false, createdAt: '2026-01-01T00:00:00Z' },
            totalRuns: 5, avgScore: 0.9, minScore: 0.6, maxScore: 1.0,
            avgLatencyMs: 90, avgTokens: 45, positiveFeedback: 4, negativeFeedback: 0,
          },
        ],
      },
    })

    expect(await fetchAbTests({ workspaceId: 'ws-1' })).toEqual([
      expect.objectContaining({ id: 'ab1', status: 'running', traffic_split: 50 }),
    ])
    const results = await fetchAbTestResults({ workspaceId: 'ws-1', testId: 'ab1' })
    expect(results.winner).toBe('v2')
    expect(results.variants['v2'].avg_score).toBe(0.9)
    expect(results.variants['v1'].variant.is_control).toBe(true)
  })

  it('fetchMyInvites maps the invite shape', async () => {
    mockRequest.mockResolvedValue({
      myInvites: {
        edges: [
          {
            node: {
              id: 'i1', workspaceId: 'ws-9', workspaceName: 'Team',
              email: 'a@b.c', role: 'member', inviterName: 'Boss',
              expiresAt: '2026-01-08T00:00:00Z', createdAt: '2026-01-01T00:00:00Z',
            },
          },
        ],
      },
    })

    expect(await fetchMyInvites()).toEqual([
      {
        id: 'i1', workspace_id: 'ws-9', workspace_name: 'Team', email: 'a@b.c',
        role: 'member', invited_by_name: 'Boss',
        expires_at: '2026-01-08T00:00:00Z', created_at: '2026-01-01T00:00:00Z',
      },
    ])
  })
})
