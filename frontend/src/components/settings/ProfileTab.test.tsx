import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import ProfileTab from './ProfileTab'
import { useAuthStore } from '@/stores/authStore'
import { useProfile } from '@/api/profile'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

vi.mock('@/services/firebase', () => ({
  uploadAvatar: vi.fn(),
  firebaseAuth: null,
  resendVerificationEmail: vi.fn(),
  reloadFirebaseUser: vi.fn(),
  firebaseSignOut: vi.fn(),
  deleteAvatar: vi.fn(),
}))

vi.mock('@/api/profile', () => ({
  useProfile: vi.fn(),
}))

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderTab() {
  return render(
    <QueryClientProvider client={queryClient}>
      <ProfileTab />
    </QueryClientProvider>,
  )
}

describe('ProfileTab - refresh failure', () => {
  const refetch = vi.fn()

  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'tok', refreshToken: '', isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.com', username: 'ab', fullName: 'Ada B', avatarUrl: undefined, isSuperuser: false },
    })
    // The profile fetch failed on the server: the tab falls back to
    // the auth-store snapshot, so the form still renders.
    ;(useProfile as any).mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
      error: { response: { status: 503, data: { detail: 'Profile store is down' } } },
      refetch,
      isFetching: false,
    })
  })

  it('shows the server reason and status in the refresh banner, with a working Retry', async () => {
    const user = userEvent.setup()
    renderTab()

    expect(await screen.findByText(/Couldn't refresh your profile from the server/)).toBeInTheDocument()
    expect(screen.getByText(/Status 503: Profile store is down/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => {
      expect(refetch).toHaveBeenCalled()
    })
  })

  it('does not claim the email is verified from the fallback alone', async () => {
    // Regression: the fallback profile hardcoded is_verified: true,
    // so a failed refresh showed a green "Verified" tick the server
    // never confirmed. The store holds no verification state, so
    // unknown reads as not verified until Firebase says otherwise.
    renderTab()

    expect(await screen.findByText(/Not verified/)).toBeInTheDocument()
    expect(screen.getByText(/Your email isn't verified yet/)).toBeInTheDocument()
  })
})
