import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { keys } from './keys'
import { fetchWorkspaces, useSelectedWorkspace, useWorkspaceList, useWorkspaceListState, useWorkspaces } from './workspaces'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

vi.mock('@/services/demo', () => ({
  fetchDemoWorkspace: vi.fn(),
  fetchSetupStatus: vi.fn(),
}))

import api from '@/services/api'
import { fetchDemoWorkspace } from '@/services/demo'

const OWN = [
  { id: 'ws-1', name: 'Alpha', slug: 'alpha', description: null, role: 'owner', is_demo: false, created_at: '2026-01-01T00:00:00Z', member_count: 1 },
  { id: 'ws-2', name: 'Beta', slug: 'beta', description: null, role: 'member', is_demo: false, created_at: '2026-01-01T00:00:00Z', member_count: 2 },
]

const DEMO = {
  id: 'demo-1', name: 'Demo Workspace', slug: 'demo', description: null, is_demo: true,
  counts: { agents: 0, workflows: 0, prompts: 0, tools: 0, memory_entries: 0, artifacts: 0 },
  published_agents: [],
}

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children)
}

function asSignedIn() {
  useAuthStore.setState({
    accessToken: 'tok', refreshToken: '', isAuthenticated: true, justSignedIn: false,
    user: { id: 'u-1', email: 'u@example.com', username: 'user', fullName: 'User' },
    signedInAt: Date.now(),
  })
}

function asGuest() {
  useAuthStore.setState({
    accessToken: null, refreshToken: null, user: null,
    isAuthenticated: false, justSignedIn: false, signedInAt: null,
  })
}

describe('fetchWorkspaces', () => {
  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
  })

  it('maps REST rows to list items, carrying the backend is_personal flag', async () => {
    ;(api.get as any).mockResolvedValue({ data: OWN })
    const list = await fetchWorkspaces()
    expect(api.get).toHaveBeenCalledWith('/workspaces/', { timeout: 10_000 })
    expect(list).toHaveLength(2)
    expect(list[0]).toEqual({
      id: 'ws-1', name: 'Alpha', slug: 'alpha', description: null,
      is_personal: false, role: 'owner', created_at: '2026-01-01T00:00:00Z',
      is_demo: false, member_count: 1,
    })
  })

  it('maps is_personal true from the backend row', async () => {
    ;(api.get as any).mockResolvedValue({
      data: [{ id: 'ws-p', name: 'Personal', slug: 'personal', is_personal: true }],
    })
    const list = await fetchWorkspaces()
    expect(list[0].is_personal).toBe(true)
  })
})

describe('useWorkspaces', () => {
  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
    asSignedIn()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: OWN })
      return Promise.resolve({ data: [] })
    })
  })

  it('fetches the workspace list once under one key, however many hooks mount', async () => {
    // The acceptance: every switcher reflects the same selection
    // because every switcher reads the same cached list. Two hooks
    // mounting at once must produce one network request.
    const first = renderHook(() => useWorkspaces(), { wrapper })
    const second = renderHook(() => useWorkspaces(), { wrapper })

    await waitFor(() => expect(first.result.current.isSuccess).toBe(true))
    await waitFor(() => expect(second.result.current.isSuccess).toBe(true))

    const calls = (api.get as any).mock.calls.filter((c: any[]) => c[0] === '/workspaces/')
    expect(calls).toHaveLength(1)
    expect(first.result.current.data).toEqual(second.result.current.data)
    expect(queryClient.getQueryData(keys.workspaces)).toBeDefined()
  })

  it('never fires the list request for guests', async () => {
    asGuest()
    const { result } = renderHook(() => useWorkspaces(), { wrapper })
    await new Promise((r) => setTimeout(r, 50))
    expect(result.current.isFetching).toBe(false)
    expect((api.get as any).mock.calls.map((c: any[]) => c[0])).not.toContain('/workspaces/')
  })
})

describe('useWorkspaceList', () => {
  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: OWN })
      return Promise.resolve({ data: [] })
    })
    ;(fetchDemoWorkspace as any).mockResolvedValue(DEMO)
  })

  it('merges the demo workspace in for guests only', async () => {
    asGuest()
    queryClient.setQueryData(keys.demoWorkspace, DEMO)
    const { result } = renderHook(() => useWorkspaceList(), { wrapper })
    await waitFor(() => expect(result.current).toHaveLength(1))
    expect(result.current[0]).toMatchObject({ id: 'demo-1', name: 'Demo Workspace', is_demo: true })
  })

  it('never lists the demo workspace for a signed-in user, even with a stale cached demo entry', async () => {
    asSignedIn()
    queryClient.setQueryData(keys.demoWorkspace, DEMO)
    const { result } = renderHook(() => useWorkspaceList(), { wrapper })
    await waitFor(() => expect(result.current).toHaveLength(2))
    expect(result.current.map((w) => w.id)).toEqual(['ws-1', 'ws-2'])
  })
})

describe('useSelectedWorkspace', () => {
  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
    asSignedIn()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: OWN })
      return Promise.resolve({ data: [] })
    })
    useWorkspaceStore.getState().clearSelectedWorkspace()
  })

  it('derives the name from the list: rename the list row and the name follows', async () => {
    useWorkspaceStore.getState().setSelectedWorkspace('ws-1')
    const { result, rerender } = renderHook(() => useSelectedWorkspace(), { wrapper })

    await waitFor(() => expect(result.current.name).toBe('Alpha'))
    expect(result.current.id).toBe('ws-1')

    // A rename invalidates the list; the derived name follows the
    // refetched row. The store is never written.
    queryClient.setQueryData(keys.workspaces, [
      { ...OWN[0], name: 'Alpha Renamed' },
      OWN[1],
    ])
    rerender()
    await waitFor(() => expect(result.current.name).toBe('Alpha Renamed'))
    expect(useWorkspaceStore.getState().selectedWorkspaceId).toBe('ws-1')
  })

  it('returns a null name when the selected id is not in the list', async () => {
    useWorkspaceStore.getState().setSelectedWorkspace('ws-gone')
    const { result } = renderHook(() => useSelectedWorkspace(), { wrapper })
    await waitFor(() => expect(result.current.id).toBe('ws-gone'))
    expect(result.current.name).toBeNull()
  })
})

describe('useWorkspaceListState', () => {
  beforeEach(() => {
    // No retry delay in tests: the query-level retry would otherwise
    // schedule the second attempt at the default 1000ms, exactly when
    // waitFor below times out.
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0 } } })
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: OWN })
      return Promise.resolve({ data: [] })
    })
    ;(fetchDemoWorkspace as any).mockResolvedValue(DEMO)
    useWorkspaceStore.getState().clearSelectedWorkspace()
  })

  it('reports loading while the list is in flight', async () => {
    asSignedIn()
    ;(api.get as any).mockImplementation(() => new Promise(() => {}))
    const { result } = renderHook(() => useWorkspaceListState(), { wrapper })
    expect(result.current.isLoading).toBe(true)
    expect(result.current.isError).toBe(false)
    expect(result.current.list).toEqual([])
  })

  it('reports an error and an empty list when the fetch fails, and refetch retries', async () => {
    asSignedIn()
    // Persistent rejection, not Once mocks: a queued Once rejection
    // left over from a failed attempt would leak into the next test.
    ;(api.get as any).mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useWorkspaceListState(), { wrapper })

    await waitFor(() => expect(result.current.isError).toBe(true))
    expect(result.current.list).toEqual([])

    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: OWN })
      return Promise.resolve({ data: [] })
    })
    result.current.refetch()
    await waitFor(() => expect(result.current.list).toHaveLength(2))
    expect(result.current.isError).toBe(false)
  })

  it('reports demo loading for guests', async () => {
    asGuest()
    ;(fetchDemoWorkspace as any).mockImplementation(() => new Promise(() => {}))
    const { result } = renderHook(() => useWorkspaceListState(), { wrapper })
    expect(result.current.isLoading).toBe(true)
    expect(result.current.list).toEqual([])
  })
})
