import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Artifacts, { artifactContent, downloadArtifact } from './Artifacts'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

describe('artifactContent / downloadArtifact', () => {
  it('prefers stored content, falls back to metadata JSON, else null', () => {
    const base = { id: 'a1', name: 'notes.md', content_type: 'text/markdown', size_bytes: 10, version: 1, created_at: '2026-12-05T00:00:00Z' }
    expect(artifactContent({ ...base, artifact_metadata: { content: '# Hi' } })).toBe('# Hi')
    expect(artifactContent({ ...base, artifact_metadata: { key: 'value' } })).toBe('{\n  "key": "value"\n}')
    expect(artifactContent({ ...base, artifact_metadata: null })).toBeNull()
    expect(artifactContent({ ...base })).toBeNull()
  })

  it('downloads the content as a file named after the artifact', () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const origCreateObjectURL = URL.createObjectURL
    const origRevoke = URL.revokeObjectURL
    URL.createObjectURL = () => 'blob:fake'
    URL.revokeObjectURL = () => {}
    try {
      downloadArtifact({ id: 'a1', name: 'notes.md', content_type: 'text/markdown', size_bytes: 10, version: 1, created_at: '2026-12-05T00:00:00Z', artifact_metadata: { content: '# Hi' } })
      expect(clickSpy).toHaveBeenCalledTimes(1)
    } finally {
      clickSpy.mockRestore()
      URL.createObjectURL = origCreateObjectURL
      URL.revokeObjectURL = origRevoke
    }
  })

  it('does nothing when there is no stored content', () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      downloadArtifact({ id: 'a1', name: 'empty.bin', content_type: 'application/octet-stream', size_bytes: 0, version: 1, created_at: '2026-12-05T00:00:00Z', artifact_metadata: null })
      expect(clickSpy).not.toHaveBeenCalled()
    } finally {
      clickSpy.mockRestore()
    }
  })
})

describe('Artifacts loading state (#523)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never })
    vi.clearAllMocks()
  })

  it('shows Loading artifacts while fetching, never 0 or No artifacts yet, then the list', async () => {
    let resolveList!: (v: unknown) => void
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/artifacts/')) return new Promise((resolve) => { resolveList = resolve })
      return Promise.resolve({ data: { role: 'owner' } })
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter>
        <QueryClientProvider client={queryClient}>
          <Artifacts />
        </QueryClientProvider>
      </MemoryRouter>,
    )
    expect(await screen.findByText('Loading artifacts…')).toBeInTheDocument()
    expect(screen.getByTestId('artifacts-loading')).toBeInTheDocument()
    expect(screen.queryByText('0 artifacts')).not.toBeInTheDocument()
    expect(screen.queryByText('No artifacts yet')).not.toBeInTheDocument()
    resolveList({
      data: [1, 2, 3].map((n) => ({
        id: `a${n}`, name: `file-${n}.txt`, content_type: 'text/plain',
        size_bytes: 10, version: 1, created_at: '2026-12-30T00:00:00Z',
      })),
    })
    expect(await screen.findByText('3 artifacts')).toBeInTheDocument()
    expect(screen.getByText('file-1.txt')).toBeInTheDocument()
  })
})
