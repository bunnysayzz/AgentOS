import { beforeEach, describe, expect, it, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import { prefetchPageData } from './prefetchPageData'
import { keys } from '@/api/keys'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn().mockResolvedValue({ data: [] }) },
}))

vi.mock('@/services/graphql', () => ({
  fetchAgents: vi.fn().mockResolvedValue([]),
  fetchEvalSuites: vi.fn().mockResolvedValue([]),
  fetchGalleryAgents: vi.fn().mockResolvedValue([]),
  fetchMemorySessions: vi.fn().mockResolvedValue([]),
  fetchOrchestrators: vi.fn().mockResolvedValue([]),
  fetchPrompts: vi.fn().mockResolvedValue([]),
  fetchPublicTools: vi.fn().mockResolvedValue([]),
  fetchTeams: vi.fn().mockResolvedValue([]),
  fetchTelemetryStats: vi.fn().mockResolvedValue({}),
  fetchTools: vi.fn().mockResolvedValue([]),
  fetchWorkflows: vi.fn().mockResolvedValue([]),
}))

import { fetchAgents, fetchPublicTools, fetchTools } from '@/services/graphql'

describe('prefetchPageData', () => {
  let client: QueryClient

  beforeEach(() => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
  })

  it('prefetches the agents list under the page query key', async () => {
    prefetchPageData(client, '/agents', 'ws-1', false)
    await vi.waitFor(() => {
      expect(client.getQueryData(keys.agents('ws-1'))).toEqual([])
    })
    expect(fetchAgents).toHaveBeenCalledWith({ workspaceId: 'ws-1' })
  })

  it('prefetches workspace and public tools together', async () => {
    prefetchPageData(client, '/tools', 'ws-1', false)
    await vi.waitFor(() => {
      expect(client.getQueryData(keys.tools('ws-1', false))).toEqual([])
      expect(client.getQueryData(keys.publicToolsList(false))).toEqual([])
    })
    expect(fetchTools).toHaveBeenCalledWith({ workspaceId: 'ws-1', includeInactive: true })
    expect(fetchPublicTools).toHaveBeenCalled()
  })

  it('never prefetches account pages for guests', async () => {
    prefetchPageData(client, '/providers', 'ws-1', true)
    prefetchPageData(client, '/evaluations', 'ws-1', true)
    await new Promise((r) => setTimeout(r, 20))
    expect(client.getQueryData(keys.providerConfigs)).toBeUndefined()
    expect(client.getQueryData(keys.evalSuites('ws-1'))).toBeUndefined()
  })

  it('workspace-scoped paths resolve to the same page', async () => {
    prefetchPageData(client, '/workspaces/ws-1/agents', 'ws-1', false)
    await vi.waitFor(() => {
      expect(fetchAgents).toHaveBeenCalledWith({ workspaceId: 'ws-1' })
    })
  })

  it('no workspace means no workspace query, unknown path is a no-op', async () => {
    prefetchPageData(client, '/agents', null, false)
    prefetchPageData(client, '/no-such-page', 'ws-1', false)
    await new Promise((r) => setTimeout(r, 20))
    expect(fetchAgents).not.toHaveBeenCalled()
  })
})
