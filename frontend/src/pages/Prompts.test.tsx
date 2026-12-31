import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Prompts from './Prompts'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), put: vi.fn() },
}))

vi.mock('@/services/graphql', () => ({
  fetchPrompts: vi.fn(),
  isGraphQLUnauthenticatedError: (err: unknown) =>
    (err as { response?: { status?: number } })?.response?.status === 401,
}))

import api from '@/services/api'
import { fetchPrompts } from '@/services/graphql'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const promptList = [
  { id: 'p1', name: 'Code Review Notes', slug: 'code-review', description: 'Review feedback', current_version: 1, created_at: '2026-08-02T10:00:00Z' },
]

function renderPrompts() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <Prompts />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Prompts new version', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue(promptList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [{ id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' }] })
      if (url === '/prompts/p1/versions/1') return Promise.resolve({ data: { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url === '/prompts/p1/render') return Promise.resolve({ data: { content: 'Review this diff: the fix', prompt_id: 'p1', version: 1 } })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: { id: 'v2', version: 2, content: 'You are a strict reviewer.' } })
      return Promise.resolve({ data: {} })
    })
  })

  it('opens an in-app modal for a new version instead of a native prompt, and saves the typed content', async () => {
    const user = userEvent.setup()
    const nativePrompt = vi.spyOn(window, 'prompt')
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    expect(await screen.findByText('Version History')).toBeInTheDocument()

    await user.click(screen.getByText('+ New Version'))

    // In-app modal, not a native window.prompt box.
    expect(nativePrompt).not.toHaveBeenCalled()
    expect(screen.getByText('New Version')).toBeInTheDocument()
    const box = screen.getByPlaceholderText(/You are a \{\{role\}\} assistant/)
    await user.type(box, 'You are a strict reviewer.')
    await user.click(screen.getByText('Create version'))

    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/prompts/p1/versions', { content: 'You are a strict reviewer.' }),
    )
    expect(screen.queryByText('New Version')).not.toBeInTheDocument()
  }, 15000)

  it('cancel closes the modal without saving', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    await user.click(await screen.findByText('+ New Version'))
    expect(screen.getByText('New Version')).toBeInTheDocument()
    await user.click(screen.getByText('Cancel'))

    expect(screen.queryByText('New Version')).not.toBeInTheDocument()
    expect(api.post).not.toHaveBeenCalled()
  })
})

describe('Prompts create form', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue(promptList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: { id: 'p2', name: 'My Prompt', slug: 'my_prompt', current_version: 1, created_at: '2026-08-02T00:00:00Z' } })
  })

  it('has no slug field and sends a slug made from the name', async () => {
    const user = userEvent.setup()
    renderPrompts()
    await user.click(await screen.findByText('New Prompt'))
    expect(screen.getByText('Create Prompt')).toBeInTheDocument()
    expect(screen.queryByText('Slug')).not.toBeInTheDocument()
    await user.type(screen.getByPlaceholderText('My Prompt'), 'My Prompt')
    await user.type(screen.getByPlaceholderText(/You are a \{\{role\}\} assistant/), 'Be helpful.')
    await user.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/prompts',
        expect.objectContaining({ name: 'My Prompt', slug: 'my_prompt' }),
      ),
    )
  })
})

describe('Prompts version restore', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue([
      { id: 'p1', name: 'Code Review Notes', slug: 'code-review', description: 'Review feedback', current_version: 2, created_at: '2026-08-02T10:00:00Z' },
    ])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [
        { id: 'v2', version: 2, content: 'You are a strict reviewer.', commit_message: 'Stricter tone', created_at: '2026-08-03T10:00:00Z' },
        { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' },
      ] })
      if (url === '/prompts/p1/versions/2') return Promise.resolve({ data: { id: 'v2', version: 2, content: 'You are a strict reviewer.', commit_message: 'Stricter tone', created_at: '2026-08-03T10:00:00Z' } })
      if (url === '/prompts/p1/versions/1') return Promise.resolve({ data: { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: {} })
  })

  it('each older version row has one Restore button, no confirm dialog', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    expect(await screen.findByText('Version History')).toBeInTheDocument()

    // Only the older version gets a Restore button; the current one
    // has nothing to restore to.
    const restoreButtons = screen.getAllByRole('button', { name: /restore this version/i })
    expect(restoreButtons).toHaveLength(1)

    await user.click(restoreButtons[0])
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith('/prompts/p1/rollback/1'),
    )
    // No confirm dialog pops up on the way.
    expect(screen.queryByText(/rollback to v1/i)).not.toBeInTheDocument()
  }, 15000)
})

describe('Prompts detail page', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue(promptList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [{ id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' }] })
      if (url === '/prompts/p1/versions/1') return Promise.resolve({ data: { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url === '/prompts/p1/render') return Promise.resolve({ data: { content: 'Review this diff: the fix', prompt_id: 'p1', version: 1 } })
      return Promise.resolve({ data: {} })
    })
  })

  it('shows v1 in version history and the prompt body on the detail page', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    expect(await screen.findByText('Version History')).toBeInTheDocument()
    expect(screen.getByText('Initial version')).toBeInTheDocument()
    expect(await screen.findByText('Current Version (v1)')).toBeInTheDocument()
    expect(screen.getByText('Review this diff: {{diff}}')).toBeInTheDocument()
  }, 15000)

  it('render shows the rendered text from the content field, not raw JSON', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    await user.click(await screen.findByText('Render'))
    expect(await screen.findByText('Rendered Output')).toBeInTheDocument()
    expect(screen.getByText('Review this diff: the fix')).toBeInTheDocument()
    expect(screen.queryByText(/"content"/)).not.toBeInTheDocument()
  }, 15000)

  it('render failure shows an error instead of staying silent', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    ;(api.post as any).mockRejectedValueOnce({ response: { data: { detail: 'Access denied' } } })
    await user.click(await screen.findByText('Render'))
    expect(await screen.findByText('Render failed')).toBeInTheDocument()
    expect(screen.getByText('Access denied')).toBeInTheDocument()
  }, 15000)
})

describe('Prompts workspace gate', () => {
  beforeEach(() => {
    useWorkspaceStore.getState().clearSelectedWorkspace()
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue(promptList)
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return Promise.resolve({ data: [{ id: 'ws1', name: 'Personal', slug: 'personal', description: null, role: 'owner', created_at: '2026-01-01T00:00:00Z' }] })
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: {} })
  })

  it('shows a loading state, not the dead-end gate, while the workspace list is still loading', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/') return new Promise(() => {})
      return Promise.resolve({ data: [] })
    })
    renderPrompts()
    expect(await screen.findByText('Loading workspaces…')).toBeInTheDocument()
    expect(screen.queryByText('Select a workspace to view prompts')).not.toBeInTheDocument()
  })

  it('the gate has a working workspace selector: picking Personal opens the prompt list', async () => {
    // Regression (test-app bug 7): the gate showed "Select a workspace
    // to view prompts" with no selector anywhere on the page, so the
    // prompts could not be created in Personal at all.
    const user = userEvent.setup()
    renderPrompts()

    expect(await screen.findByText('Select a workspace to view prompts')).toBeInTheDocument()
    await user.click(await screen.findByRole('button', { name: /select workspace/i }))
    await user.click(await screen.findByText('Personal'))

    expect(await screen.findByText('Code Review Notes')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /new prompt/i })).toBeInTheDocument()
  })
})

describe('Prompts draft publish (#518, #519)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    // The list refetch after publish hangs: only the publish
    // response can move the header off v1.
    ;(fetchPrompts as any)
      .mockResolvedValueOnce(promptList)
      .mockImplementation(() => new Promise(() => {}))
    let draftLoads = 0
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/prompts/p1/draft') {
        draftLoads += 1
        // Draft refetches hang too, like a slow backend.
        if (draftLoads > 1) return new Promise(() => {})
        return Promise.resolve({ data: {
          has_draft: false, draft: null,
          live: { content: 'Review this diff: {{diff}}' },
          changes: [], live_version: 1, stale_base: false,
        } })
      }
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [{ id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' }] })
      if (url === '/prompts/p1/versions/1') return Promise.resolve({ data: { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' } })
      if (url === '/prompts/p1/versions/2') return Promise.resolve({ data: { id: 'v2', version: 2, content: 'Review this diff strictly: {{diff}}', commit_message: 'Published from draft', created_at: '2026-08-03T10:00:00Z' } })
      return Promise.resolve({ data: [] })
    })
    let saves = 0
    ;(api.put as any).mockImplementation((_url: string, body: any) => {
      saves += 1
      return Promise.resolve({ data: {
        has_draft: true,
        draft: { fields: body.fields, updated_at: `2026-08-03T10:0${saves}:00Z` },
        live: { content: saves === 1 ? 'Review this diff: {{diff}}' : 'Review this diff strictly: {{diff}}' },
        changes: [{ field: 'content', before: 'old', after: body.fields.content }],
        live_version: saves === 1 ? 1 : 2,
        stale_base: false,
      } })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url === '/prompts/p1/draft/publish') {
        return Promise.resolve({ data: { id: 'p1', name: 'Code Review Notes', slug: 'code-review', current_version: 2, created_at: '2026-08-02T10:00:00Z' } })
      }
      return Promise.resolve({ data: {} })
    })
  })

  it('publish moves the header, editor, and draft state to v2 without a reload, and a second save re-enables Publish', async () => {
    const user = userEvent.setup()
    renderPrompts()

    await user.click(await screen.findByText('Code Review Notes'))
    expect(await screen.findByText('Current Version (v1)')).toBeInTheDocument()
    const editor = await screen.findByTestId('draft-field-content')
    expect(editor).toHaveValue('Review this diff: {{diff}}')
    expect(screen.getByTestId('draft-publish')).toBeDisabled()

    await user.clear(editor)
    await user.type(editor, 'Review this diff strictly.')
    await user.click(screen.getByTestId('draft-save'))
    expect(await screen.findByText('Unpublished draft')).toBeInTheDocument()
    expect(screen.getByTestId('draft-publish')).toBeEnabled()

    await user.click(screen.getByTestId('draft-publish'))
    // Header, live label, and editor all move to v2 at once, even
    // though every refetch is still hanging.
    expect(await screen.findByText('Current Version (v2)')).toBeInTheDocument()
    expect(screen.getByText('Live version v2')).toBeInTheDocument()
    expect(screen.getByTestId('draft-field-content')).toHaveValue('Review this diff strictly.')
    // Content and history move with the header (#532): v2 must not
    // read as empty, and its history row must not lag the publish.
    expect(screen.getByText('Review this diff strictly.')).toBeInTheDocument()
    expect(screen.queryByText(/no content yet/)).not.toBeInTheDocument()
    expect(screen.getByText('Published from draft')).toBeInTheDocument()
    expect(screen.getByText('No draft')).toBeInTheDocument()
    expect(screen.getByTestId('draft-publish')).toBeDisabled()

    // Second save after publishing: draft state and Publish come back.
    await user.clear(screen.getByTestId('draft-field-content'))
    await user.type(screen.getByTestId('draft-field-content'), 'Review this diff kindly.')
    await user.click(screen.getByTestId('draft-save'))
    expect(await screen.findByText('Unpublished draft')).toBeInTheDocument()
    expect(screen.getByTestId('draft-publish')).toBeEnabled()
  }, 15000)

  it('the list page has no second workspace picker next to New Prompt (#519)', async () => {
    renderPrompts()
    expect(await screen.findByRole('button', { name: /new prompt/i })).toBeInTheDocument()
    // The sidebar owns the workspace picker; the page header must
    // not render another one.
    expect(screen.queryByRole('button', { name: /select workspace/i })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Workspace members & details')).not.toBeInTheDocument()
  })
})

describe('Prompts list fallback', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/prompts') return Promise.resolve({ data: promptList })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockResolvedValue({ data: {} })
  })

  it('falls back to the REST list when GraphQL fails, instead of retrying the slow fetch', async () => {
    // B2: the list sat on "Loading prompts…" for 15-19s - the GraphQL
    // attempt aborted at 10s on a cold backend, then the default 3
    // retries replayed the slow fetch with backoff. One GraphQL
    // attempt plus one REST attempt renders the list at once.
    ;(fetchPrompts as any).mockRejectedValueOnce(new Error('graphQL down'))
    renderPrompts()

    expect(await screen.findByText('Code Review Notes')).toBeInTheDocument()
    expect(fetchPrompts).toHaveBeenCalledTimes(1)
    expect(api.get).toHaveBeenCalledWith(
      '/workspaces/ws1/prompts',
      expect.objectContaining({ timeout: 10_000 }),
    )
  }, 15000)

  it('renders the list from the REST twin when GraphQL is slow, without waiting for its timeout', async () => {
    // B2 retest: the list took 25s+ on a cold backend because the REST
    // twin only started after GraphQL aborted at 10s. The twin starts
    // once GraphQL is proven slow (4s) and whichever answers first wins.
    // Advance 5s, not exactly 4s: the query mount is itself scheduled,
    // so the stagger timer starts a beat after render. 5s is still
    // well under the 10s GraphQL timeout this guards against.
    ;(fetchPrompts as any).mockImplementation(() => new Promise(() => {}))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/prompts') return Promise.resolve({ data: promptList })
      return Promise.resolve({ data: [] })
    })
    vi.useFakeTimers()
    try {
      renderPrompts()
      expect(screen.queryByText('Code Review Notes')).not.toBeInTheDocument()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000)
        // Let the winning REST promise and the query cache update
        // flush through React before asserting.
        await Promise.resolve()
        await Promise.resolve()
      })
      expect(screen.getByText('Code Review Notes')).toBeInTheDocument()
      expect(fetchPrompts).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  }, 15000)

  it('shows the error card with Retry when both transports fail', async () => {
    ;(fetchPrompts as any).mockRejectedValueOnce(new Error('graphQL down'))
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/workspaces/ws1/prompts') return Promise.reject(new Error('REST down'))
      return Promise.resolve({ data: [] })
    })
    renderPrompts()

    expect(await screen.findByText('Could not load prompts')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument()
    expect(fetchPrompts).toHaveBeenCalledTimes(1)
  }, 15000)
})

describe('Prompts label rollback feedback (#537)', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({ isAuthenticated: true, user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: false, is_superuser: false, email_verified: true } as never })
    queryClient.clear()
    vi.clearAllMocks()
    ;(fetchPrompts as any).mockResolvedValue([
      { ...promptList[0], labels: { production: 1 } },
    ])
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      if (url === '/prompts/p1/versions') return Promise.resolve({ data: [{ id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' }] })
      if (url === '/prompts/p1/versions/1') return Promise.resolve({ data: { id: 'v1', version: 1, content: 'Review this diff: {{diff}}', commit_message: 'Initial version', created_at: '2026-08-02T10:00:00Z' } })
      if (url === '/prompts/p1/draft') return Promise.resolve({ data: { has_draft: false, draft: null, live: { content: 'Review this diff: {{diff}}' }, changes: [], live_version: 1, stale_base: false } })
      return Promise.resolve({ data: [] })
    })
    ;(api.post as any).mockImplementation((url: string) => {
      if (url === '/prompts/p1/labels/production/rollback') {
        return Promise.reject({ response: { status: 400, data: { detail: 'No previous production version to roll back to' } } })
      }
      return Promise.resolve({ data: {} })
    })
  })

  it('rollback with no previous version says so inline, not silently', async () => {
    const user = userEvent.setup()
    renderPrompts()
    await user.click(await screen.findByText('Code Review Notes'))
    const chip = await screen.findByTestId('prompt-label-production')
    expect(chip).toHaveTextContent('production: v1')
    await user.click(screen.getByRole('button', { name: /roll back/i }))
    const error = await screen.findByTestId('prompt-label-error')
    expect(error).toHaveTextContent('No previous production version to roll back to')
    expect(screen.getByTestId('prompt-label-production')).toHaveTextContent('production: v1')
  })
})
