import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthStore } from '@/stores/authStore'

const { mockRequest, mockClientCtor } = vi.hoisted(() => {
  const mockRequest = vi.fn()
  const mockClientCtor = vi.fn(function (
    this: unknown,
    _url: string,
    _config?: unknown,
  ) {
    return { request: mockRequest }
  })
  return { mockRequest, mockClientCtor }
})

vi.mock('graphql-request', () => ({
  GraphQLClient: mockClientCtor,
  gql: (strings: TemplateStringsArray, ...values: unknown[]) =>
    strings.reduce(
      (acc, s, i) => acc + s + (values[i] !== undefined ? String(values[i]) : ''),
      '',
    ),
}))

vi.mock('@/services/api', () => ({
  refreshSessionToken: vi.fn(),
  logoutToLogin: vi.fn(),
}))

import { fetchDashboardStats, fetchWorkspaceStats, getGraphQLUrl } from '@/services/graphql'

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
    mockClientCtor.mockImplementation(function (
      this: unknown,
      _url: string,
      _config?: unknown,
    ) {
      return { request: mockRequest }
    })
  })

  it('passes a fetch with a timeout to the client', async () => {
    mockRequest.mockResolvedValue({ dashboardStats: { workspaceCount: 1 } })

    await fetchDashboardStats({ workspaceId: null, days: 7 })

    // A hung /graphql call used to hang the Dashboard on its skeleton
    // forever: the client gets a fetch that aborts at 30s, like axios.
    expect(mockClientCtor).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({ fetch: expect.any(Function) }),
    )
  })

  it('sends the Bearer token from the auth store', async () => {
    useAuthStore.getState().setAuth('tok-123', '', null)
    mockRequest.mockResolvedValue({ dashboardStats: { workspaceCount: 1 } })

    await fetchDashboardStats({ workspaceId: null, days: 7 })

    expect(mockClientCtor).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        headers: { Authorization: 'Bearer tok-123' },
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

    expect(mockClientCtor).toHaveBeenCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({ headers: {} }),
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
    expect(mockClientCtor).toHaveBeenLastCalledWith(
      getGraphQLUrlForTest(),
      expect.objectContaining({
        headers: { Authorization: 'Bearer fresh-tok' },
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
