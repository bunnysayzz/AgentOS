import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import SecurityTab from './SecurityTab'
import { firebaseHasPasswordProvider } from '@/services/firebase'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), patch: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderTab() {
  return render(
    <QueryClientProvider client={queryClient}>
      <SecurityTab />
    </QueryClientProvider>,
  )
}

describe('SecurityTab password form', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/auth/2fa/status') return Promise.resolve({ data: { enabled: false } })
      if (url === '/admin/setup/status') return Promise.resolve({ data: {} })
      return Promise.resolve({ data: {} })
    })
  })

  it('hides the change-password form for a Google-only account and explains why', async () => {
    vi.mocked(firebaseHasPasswordProvider).mockReturnValue(false)
    renderTab()
    await waitFor(() =>
      expect(screen.getByText(/no password stored here/)).toBeInTheDocument(),
    )
    expect(screen.queryByPlaceholderText('Enter current password')).not.toBeInTheDocument()
  })

  it('shows the change-password form when the account has a password', async () => {
    vi.mocked(firebaseHasPasswordProvider).mockReturnValue(true)
    renderTab()
    await waitFor(() =>
      expect(screen.getByPlaceholderText('Enter current password')).toBeInTheDocument(),
    )
  })

  it('shows the form when the provider is unknown', async () => {
    vi.mocked(firebaseHasPasswordProvider).mockReturnValue(null)
    renderTab()
    await waitFor(() =>
      expect(screen.getByPlaceholderText('Enter current password')).toBeInTheDocument(),
    )
  })
})
