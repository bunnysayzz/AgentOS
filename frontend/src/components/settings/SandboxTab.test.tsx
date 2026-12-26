import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import SandboxTab from './SandboxTab'
import api from '@/services/api'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

const payload = {
  status: {
    selected: null,
    providers: [
      { name: 'modal', available: false, detail: 'No Modal token pair configured.' },
      { name: 'vercel', available: false, detail: 'No Vercel token configured.' },
    ],
  },
  credentials: [
    {
      provider: 'modal', configured: false, source: null, hint: null,
      fields: ['token_id', 'token_secret'], env: ['MODAL_TOKEN_ID', 'MODAL_TOKEN_SECRET'],
      guide: {
        label: 'Modal', free: '$30/month recurring credit.',
        steps: ['Create a token pair.', 'Paste both below.'],
        url: 'https://modal.com/settings/tokens',
      },
    },
  ],
}

describe('SandboxTab', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockResolvedValue({ data: payload } as never)
    vi.mocked(api.put).mockResolvedValue({ data: {} } as never)
  })

  it('shows guide and saves pasted key, then clears fields', async () => {
    const user = userEvent.setup()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <SandboxTab />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/30\/month recurring/)).toBeTruthy()
    await user.type(screen.getByLabelText('modal Token ID'), 'ak-test')
    await user.type(screen.getByLabelText('modal Token secret'), 'as-secret')
    await user.click(screen.getByRole('button', { name: /Save Modal key/ }))
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/sandbox/credentials/modal', {
        token_id: 'ak-test', token_secret: 'as-secret',
      })
    })
    await waitFor(() => {
      expect((screen.getByLabelText('modal Token secret') as HTMLInputElement).value).toBe('')
    })
  })
})
