import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Knowledge from './Knowledge'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useToastStore } from '@/stores/toastStore'
import { useConfirmStore } from '@/stores/confirmStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

function renderKnowledge() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Knowledge />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Knowledge', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never,
    })
    vi.clearAllMocks()
    useToastStore.setState({ toasts: [] })
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/knowledge/embeddings/status')) {
        return Promise.resolve({
          data: {
            configured: false,
            provider: null,
            model: null,
            available_providers: ['openai'],
            embedded_chunks: 0,
            total_chunks: 0,
          },
        })
      }
      if (url.endsWith('/knowledge/search')) {
        return Promise.resolve({
          data: {
            query: 'refund',
            sufficient: true,
            citations: [
              {
                n: 1,
                document_id: 'd1',
                document_name: 'policy.md',
                chunk_index: 0,
                heading: 'Refund policy',
                excerpt: 'Refunds are issued within 14 days.',
                score: 0.95,
                match: 'semantic',
                similarity: 0.91,
              },
            ],
          },
        })
      }
      return Promise.resolve({ data: { documents: [] } })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url.endsWith('/parse-preview')) {
        return Promise.resolve({
          data: {
            name: 'policy.md',
            char_count: 60,
            chunk_count: 1,
            chunks_truncated: false,
            warnings: [],
            chunks: [
              {
                index: 0,
                text: '# Refund policy\n\nRefunds are issued within 14 days.',
                char_start: 0,
                char_end: 60,
                heading: 'Refund policy',
              },
            ],
          },
        })
      }
      return Promise.resolve({ data: { id: 'd1' } })
    })
  })

  it('previews chunks before ingest is enabled, then adds', async () => {
    const user = userEvent.setup()
    renderKnowledge()
    expect(await screen.findByText('No documents yet')).toBeInTheDocument()
    await user.type(screen.getByTestId('knowledge-name'), 'policy.md')
    await user.type(
      screen.getByTestId('knowledge-content'),
      '# Refund policy\n\nRefunds are issued within 14 days.',
    )
    expect(screen.getByTestId('knowledge-ingest')).toBeDisabled()
    await user.click(screen.getByTestId('knowledge-preview'))
    expect(await screen.findByText(/1 chunk from 60 chars/)).toBeInTheDocument()
    expect(screen.getByText(/Chunk 0 · Refund policy/)).toBeInTheDocument()
    expect(screen.getByTestId('knowledge-ingest')).toBeEnabled()
    await user.click(screen.getByTestId('knowledge-ingest'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/knowledge/documents',
        expect.objectContaining({ name: 'policy.md' }),
      ),
    )
  })

  it('long document names wrap instead of overflowing at phone width (#378)', async () => {
    const longName = 'a-very-long-unbroken-document-name-that-keeps-going.md'
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/knowledge/documents')) {
        return Promise.resolve({
          data: { documents: [{ id: 'd1', name: longName, char_count: 10, chunk_count: 1 }] },
        })
      }
      return Promise.resolve({ data: {} })
    })
    renderKnowledge()
    const name = await screen.findByText(longName)
    expect(name.className).toContain('break-words')
    expect(name.className).toContain('min-w-0')
    expect(screen.getByTestId('knowledge-search-input').className).toContain('min-w-0')
  })

  it('test search shows numbered citations', async () => {
    const user = userEvent.setup()
    renderKnowledge()
    await user.type(screen.getByTestId('knowledge-search-input'), 'refund')
    await user.click(screen.getByTestId('knowledge-search'))
    expect(
      await screen.findByText(/\[1\] policy\.md \/ Refund policy · chunk 0/),
    ).toBeInTheDocument()
    expect(
      screen.getByText('Refunds are issued within 14 days.'),
    ).toBeInTheDocument()
    expect(screen.getByTestId('knowledge-citation-match')).toHaveTextContent(
      'semantic · 91% similar',
    )
  })

  it('long search shows progress, then results (#537)', async () => {
    const user = userEvent.setup()
    let resolveSearch: (value: unknown) => void = () => {}
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/knowledge/search')) {
        return new Promise((resolve) => { resolveSearch = resolve })
      }
      if (url.endsWith('/knowledge/documents')) return Promise.resolve({ data: { documents: [] } })
      if (url.endsWith('/knowledge/embeddings')) {
        return Promise.resolve({ data: { configured: false, available_providers: [], embedded_chunks: 0, total_chunks: 0 } })
      }
      return Promise.resolve({ data: {} })
    })
    renderKnowledge()
    await user.type(screen.getByTestId('knowledge-search-input'), 'refund')
    await user.click(screen.getByTestId('knowledge-search'))
    expect(await screen.findByTestId('knowledge-search-progress')).toHaveTextContent(/Searching your documents/)
    expect(screen.getByTestId('knowledge-search')).toHaveTextContent('Searching...')
    resolveSearch({ data: { citations: [], sufficient: false } })
    expect(await screen.findByTestId('knowledge-no-citations')).toBeInTheDocument()
    expect(screen.queryByTestId('knowledge-search-progress')).not.toBeInTheDocument()
  })

  it('clears search citations when a document is deleted (#455)', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/knowledge/search')) {
        return Promise.resolve({
          data: {
            citations: [{
              n: 1, document_id: 'd1', document_name: 'policy.md', chunk_index: 0,
              heading: 'Refund policy', excerpt: 'Refunds are issued within 14 days.',
              score: 0.95, match: 'semantic', similarity: 0.91,
            }],
          },
        })
      }
      if (url.endsWith('/knowledge/documents')) {
        return Promise.resolve({
          data: { documents: [{ id: 'd1', name: 'policy.md', char_count: 10, chunk_count: 1 }] },
        })
      }
      return Promise.resolve({ data: {} })
    })
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderKnowledge()
    await screen.findByText('policy.md')
    await user.type(screen.getByTestId('knowledge-search-input'), 'refund')
    await user.click(screen.getByTestId('knowledge-search'))
    expect(await screen.findByTestId('knowledge-citation')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: /delete/i }))
    await useConfirmStore.getState().options!.onConfirm()
    await waitFor(() =>
      expect(screen.queryByTestId('knowledge-citation')).not.toBeInTheDocument(),
    )
  })

  it('semantic panel saves provider and model', async () => {
    const user = userEvent.setup()
    ;(api.put as any).mockResolvedValue({
      data: {
        configured: true,
        provider: 'openai',
        model: 'text-embedding-3-small',
        available_providers: ['openai'],
        embedded_chunks: 0,
        total_chunks: 0,
      },
    })
    renderKnowledge()
    expect(
      await screen.findByText(/Off \(optional\): keyword search still works/),
    ).toBeInTheDocument()
    await user.selectOptions(
      screen.getByTestId('knowledge-embedding-provider'),
      'openai',
    )
    await user.type(
      screen.getByTestId('knowledge-embedding-model'),
      'text-embedding-3-small',
    )
    await user.click(screen.getByTestId('knowledge-embedding-save'))
    await waitFor(() =>
      expect(api.put).toHaveBeenCalledWith(
        '/workspaces/ws1/knowledge/embeddings/config',
        { provider: 'openai', model: 'text-embedding-3-small' },
      ),
    )
  })
  it('ingest surfaces warnings and embedded count, refreshes semantic panel (#425)', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockImplementation((url: string) => {
      if (url.endsWith('/parse-preview')) {
        return Promise.resolve({
          data: {
            name: 'policy.md', char_count: 60, chunk_count: 2,
            chunks_truncated: false, warnings: [],
            chunks: [{ index: 0, text: 'x', char_start: 0, char_end: 1 }],
          },
        })
      }
      return Promise.resolve({
        data: {
          id: 'd1', name: 'policy.md', chunk_count: 2,
          embedded_chunk_count: 0,
          warnings: ['Embedding failed (provider down) Stored for keyword search only.'],
        },
      })
    })
    renderKnowledge()
    await screen.findByText('No documents yet')
    const statusCalls = () =>
      (api.get as any).mock.calls.filter((c: unknown[]) =>
        String(c[0]).endsWith('/knowledge/embeddings/status'),
      ).length
    const before = statusCalls()
    await user.type(screen.getByTestId('knowledge-name'), 'policy.md')
    await user.type(screen.getByTestId('knowledge-content'), 'some text')
    await user.click(screen.getByTestId('knowledge-preview'))
    await user.click(await screen.findByTestId('knowledge-ingest'))
    await waitFor(() => {
      const toasts = useToastStore.getState().toasts
      expect(toasts).toHaveLength(1)
      expect(toasts[0].type).toBe('warning')
      expect(toasts[0].message).toContain('Embedding failed')
      expect(toasts[0].message).toContain('0 of 2 chunks embedded')
    })
    // Semantic panel query was invalidated, not left stale.
    await waitFor(() => expect(statusCalls()).toBeGreaterThan(before))
  })

  it('delete refreshes the semantic panel too (#425)', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.endsWith('/knowledge/embeddings/status')) {
        return Promise.resolve({
          data: {
            configured: true, provider: 'openai', model: 'm',
            available_providers: ['openai'], embedded_chunks: 1, total_chunks: 1,
          },
        })
      }
      if (url.endsWith('/knowledge/documents')) {
        return Promise.resolve({
          data: { documents: [{ id: 'd1', name: 'policy.md', char_count: 10, chunk_count: 1 }] },
        })
      }
      return Promise.resolve({ data: [] })
    })
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderKnowledge()
    await screen.findByText('policy.md')
    const statusCalls = () =>
      (api.get as any).mock.calls.filter((c: unknown[]) =>
        String(c[0]).endsWith('/knowledge/embeddings/status'),
      ).length
    const before = statusCalls()
    await user.click(screen.getByRole('button', { name: /delete/i }))
    const options = useConfirmStore.getState().options
    expect(options).not.toBeNull()
    await options!.onConfirm()
    await waitFor(() =>
      expect(api.delete).toHaveBeenCalledWith('/workspaces/ws1/knowledge/documents/d1'),
    )
    await waitFor(() => expect(statusCalls()).toBeGreaterThan(before))
  })

  it('pdf pick previews page-numbered chunks and ingests the file', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockImplementation((url: string) => {
      if (url.endsWith('/parse-preview/pdf')) {
        return Promise.resolve({
          data: {
            name: 'policy.pdf', source_format: 'pdf', page_count: 2,
            char_count: 80, chunk_count: 1, chunks_truncated: false,
            warnings: [],
            chunks: [{
              index: 0, text: 'Refunds within fourteen days.',
              char_start: 0, char_end: 30, page_number: 2,
            }],
          },
        })
      }
      return Promise.resolve({
        data: { id: 'd2', name: 'policy.pdf', chunk_count: 1, warnings: [] },
      })
    })
    renderKnowledge()
    const file = new File(['%PDF-fake'], 'policy.pdf', {
      type: 'application/pdf',
    })
    await user.upload(screen.getByTestId('knowledge-pdf-file'), file)
    expect(await screen.findByTestId('knowledge-pdf-name')).toHaveTextContent(
      /policy\.pdf selected/,
    )
    await user.click(screen.getByTestId('knowledge-preview'))
    expect(await screen.findByText(/1 chunk from 80 chars across 2 pages/)).toBeInTheDocument()
    expect(screen.getByText(/Chunk 0 · page 2/)).toBeInTheDocument()
    await user.click(screen.getByTestId('knowledge-ingest'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/knowledge/documents/pdf',
        expect.any(FormData),
        expect.objectContaining({
          headers: { 'Content-Type': 'multipart/form-data' },
        }),
      ),
    )
  })

  it('guest sees Sign in to create and no add-document form (#521)', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderKnowledge()
    expect(await screen.findByText(/Read-only demo knowledge/)).toBeInTheDocument()
    const links = screen.getAllByRole('link', { name: 'Sign in to create' })
    expect(links.length).toBeGreaterThan(0)
    expect(links[0]).toHaveAttribute(
      'href',
      '/login?next=/knowledge&reason=Adding+knowledge+needs+an+account',
    )
    expect(screen.queryByTestId('knowledge-name')).not.toBeInTheDocument()
    expect(screen.queryByTestId('knowledge-content')).not.toBeInTheDocument()
    expect(screen.queryByTestId('knowledge-ingest')).not.toBeInTheDocument()
    expect(screen.queryByText('Add a document')).not.toBeInTheDocument()
    // Search stays available to guests.
    expect(screen.getByTestId('knowledge-search-input')).toBeInTheDocument()
  })
})
