import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import DraftReview from './DraftReview'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), put: vi.fn(), post: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const review = {
  has_draft: true,
  draft: {
    fields: { name: 'Renamed', system_prompt: 'Draft prompt' },
    updated_at: '2026-12-16T10:00:00Z',
  },
  live: { name: 'Live name', system_prompt: 'Live prompt' },
  changes: [
    { field: 'name', before: 'Live name', after: 'Renamed' },
    {
      field: 'system_prompt',
      before: 'Live prompt',
      after: 'Draft prompt',
      line_diff: ['--- live', '+++ draft', '-Live prompt', '+Draft prompt'],
    },
  ],
  live_version: 3,
  stale_base: false,
}

function renderPanel() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <DraftReview
        title="Draft and publish changes"
        draftPath="/workspaces/ws1/agents/a1/draft"
        fields={[
          { key: 'name', label: 'Name' },
          { key: 'system_prompt', label: 'System prompt', type: 'textarea' },
        ]}
      />
    </QueryClientProvider>,
  )
}

describe('DraftReview', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.get as any).mockResolvedValue({ data: review })
    ;(api.put as any).mockResolvedValue({ data: review })
    ;(api.post as any).mockResolvedValue({ data: {} })
    ;(api.delete as any).mockResolvedValue({ data: { discarded: true } })
  })

  it('shows the server diff and unpublished state', async () => {
    renderPanel()
    expect(await screen.findByText('Unpublished draft')).toBeInTheDocument()
    expect(screen.getByText(/2 fields change on publish/)).toBeInTheDocument()
    expect(screen.getByText(/\+Draft prompt/)).toBeInTheDocument()
    expect(screen.getByTestId('draft-field-name')).toHaveValue('Renamed')
  })

  it('saves edits as a draft and publishes on demand', async () => {
    const user = userEvent.setup()
    renderPanel()
    const name = await screen.findByTestId('draft-field-name')
    await user.clear(name)
    await user.type(name, 'Second rename')
    await user.click(screen.getByTestId('draft-save'))
    await waitFor(() =>
      expect(api.put).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/a1/draft',
        { fields: { name: 'Second rename', system_prompt: 'Draft prompt' } },
      ),
    )
    await user.click(screen.getByTestId('draft-publish'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/a1/draft/publish',
      ),
    )
  })
})
