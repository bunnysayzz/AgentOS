import { afterEach, describe, expect, it, vi } from 'vitest'
import { buildDemoChatStreamUrl, buildMcpStreamUrl, buildRunPath, buildRunStreamUrl, openStream } from './streaming'
import { useAuthStore } from '@/stores/authStore'

function countApiV1(url: string): number {
  return url.split('/api/v1').length - 1
}

function setRuntimeEnv(values: Record<string, string>) {
  ;(window as unknown as { __AGENTOS_ENV__?: Record<string, string> }).__AGENTOS_ENV__ = values
}

afterEach(() => {
  delete (window as unknown as { __AGENTOS_ENV__?: unknown }).__AGENTOS_ENV__
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

describe('buildRunStreamUrl', () => {
  it.each([
    ['agent', 'ws-1', 'agent-1', '/workspaces/ws-1/agents/agent-1/runs'],
    ['team', 'ws-1', 'team-1', '/workspaces/ws-1/teams/team-1/runs'],
    ['orchestrator', 'ws-1', 'orch-1', '/workspaces/ws-1/orchestrators/orch-1/runs'],
  ] as const)('builds the %s run stream URL with /api/v1 exactly once', (kind, wsId, targetId, path) => {
    const url = buildRunStreamUrl(kind, wsId, targetId)
    // Regression test for G2/T2: the old hand-built URL doubled the
    // prefix (${API_BASE}/api/v1/...) while API_BASE already ends in
    // /api/v1, so every run chat 404d and silently fell back to sync.
    // A stringContaining check would pass on the doubled URL too, so
    // count the occurrences: exactly one, and the full path matches.
    expect(countApiV1(url)).toBe(1)
    expect(url).toBe(`http://localhost:8000/api/v1${path}`)
  })

  it('builds the guest demo chat stream URL with /api/v1 exactly once', () => {
    const url = buildDemoChatStreamUrl()
    expect(countApiV1(url)).toBe(1)
    expect(url).toBe('http://localhost:8000/api/v1/demo/chat')
  })

  it('builds the MCP gateway stream URL with /api/v1 exactly once', () => {
    const url = buildMcpStreamUrl()
    expect(countApiV1(url)).toBe(1)
    expect(url).toBe('http://localhost:8000/api/v1/mcp/chat/stream')
  })

  it('does not double the prefix when the base URL has a trailing slash', () => {
    vi.stubEnv('VITE_API_URL', 'http://localhost:8000/api/v1/')
    const url = buildRunStreamUrl('agent', 'ws-1', 'agent-1')
    expect(countApiV1(url)).toBe(1)
    expect(url).toBe('http://localhost:8000/api/v1/workspaces/ws-1/agents/agent-1/runs')
    expect(url).not.toContain('//workspaces')
  })

  it('uses the runtime /config.js base URL when one is set', () => {
    setRuntimeEnv({ VITE_API_URL: 'https://api.example.com/api/v1/' })
    const url = buildRunStreamUrl('team', 'ws-9', 'team-9')
    expect(countApiV1(url)).toBe(1)
    expect(url).toBe('https://api.example.com/api/v1/workspaces/ws-9/teams/team-9/runs')
  })

  it('buildRunPath is the same path the stream URL and the sync fallback share', () => {
    expect(buildRunPath('agent', 'ws-1', 'agent-1')).toBe('/workspaces/ws-1/agents/agent-1/runs')
    expect(buildRunStreamUrl('agent', 'ws-1', 'agent-1')).toBe(
      `http://localhost:8000/api/v1${buildRunPath('agent', 'ws-1', 'agent-1')}`,
    )
  })
})

describe('openStream', () => {
  it('POSTs JSON with the session token and returns the response', async () => {
    useAuthStore.setState({ accessToken: 'tok-1' } as never)
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, body: 'stream' })
    vi.stubGlobal('fetch', fetchMock)

    const res = await openStream('http://localhost:8000/api/v1/mcp/chat/stream', { stream: true })

    expect(res).toEqual({ ok: true, body: 'stream' })
    expect(fetchMock).toHaveBeenCalledWith(
      'http://localhost:8000/api/v1/mcp/chat/stream',
      expect.objectContaining({
        method: 'POST',
        body: JSON.stringify({ stream: true }),
        headers: expect.objectContaining({
          'Content-Type': 'application/json',
          Authorization: 'Bearer tok-1',
        }),
      }),
    )
    useAuthStore.setState({ accessToken: null } as never)
  })

  it('returns null when the fetch itself fails, never throws', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('offline')))
    const res = await openStream('http://localhost:8000/api/v1/mcp/chat/stream', {})
    expect(res).toBeNull()
  })
})
