import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import SandboxTab from './SandboxTab'
import api from '@/services/api'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn() },
}))

const payload = {
  status: {
    selected: 'monty',
    providers: [
      { name: 'monty', available: true, detail: 'Monty sandboxed Python subset, no external key.' },
      { name: 'microsandbox', available: false, detail: 'Needs /dev/kvm (KVM host).' },
      { name: 'docker_gvisor', available: false, detail: 'Docker is not installed on this host.' },
      { name: 'pyodide', available: true, detail: 'Capability-limited pure-Python tier.' },
    ],
  },
}

describe('SandboxTab', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockResolvedValue({ data: payload } as never)
  })

  it('shows monty selected, honest subset, and no key paste fields', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <SandboxTab />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/Auto currently picks monty/)).toBeTruthy()
    expect(screen.getByText(/no external key or account is needed/)).toBeTruthy()
    expect(screen.getByText(/no numpy, pandas or/)).toBeTruthy()
    expect(api.get).toHaveBeenCalledWith('/sandbox/status')
    expect(screen.queryByLabelText(/Token/)).toBeNull()
    expect(screen.queryByRole('button', { name: /Save/ })).toBeNull()
  })
})
