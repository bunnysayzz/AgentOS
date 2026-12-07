import { beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createElement, type ReactNode } from 'react'
import { keys } from './keys'
import { useProfile } from './profile'

vi.mock('@/services/graphql', () => ({
  fetchViewer: vi.fn(),
}))

import { fetchViewer } from '@/services/graphql'

const PROFILE = {
  id: 'u-1', email: 'u@example.com', username: 'user', full_name: 'User',
  avatar_url: null, is_active: true, is_superuser: false, is_verified: true,
  last_login_at: null, created_at: '', updated_at: null,
}

let queryClient: QueryClient

function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children)
}

describe('useProfile', () => {
  beforeEach(() => {
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    vi.clearAllMocks()
    ;(fetchViewer as any).mockResolvedValue(PROFILE)
  })

  it('is the one profile source: one fetch under one key, however many readers mount', async () => {
    // T23 F4: the viewer profile is fetched in exactly one place.
    const first = renderHook(() => useProfile(), { wrapper })
    const second = renderHook(() => useProfile(), { wrapper })

    await waitFor(() => expect(first.result.current.isSuccess).toBe(true))
    await waitFor(() => expect(second.result.current.isSuccess).toBe(true))

    expect(fetchViewer).toHaveBeenCalledTimes(1)
    expect(first.result.current.data).toEqual(PROFILE)
    expect(second.result.current.data).toEqual(PROFILE)
    expect(queryClient.getQueryData(keys.profile)).toEqual(PROFILE)
  })
})
