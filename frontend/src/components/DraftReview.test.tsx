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

  it('save, publish, and a second save update the panel from the mutation responses (#518)', async () => {
    // Refetches after the first load hang, so only the mutation
    // responses can move the panel. Invalidating alone used to
    // leave "No draft" and a disabled Publish after a save, and
    // revert the editor to the old live text after a publish.
    const user = userEvent.setup()
    const noDraft = {
      has_draft: false,
      draft: null,
      live: { name: 'Live name', system_prompt: 'Live prompt' },
      changes: [],
      live_version: 1,
      stale_base: false,
    }
    ;(api.get as any)
      .mockResolvedValueOnce({ data: noDraft })
      .mockImplementation(() => new Promise(() => {}))
    let saves = 0
    ;(api.put as any).mockImplementation((_path: string, body: any) => {
      saves += 1
      return Promise.resolve({
        data: {
          ...noDraft,
          has_draft: true,
          draft: { fields: body.fields, updated_at: `2026-12-30T10:0${saves}:00Z` },
          changes: [{ field: 'name', before: 'Live name', after: body.fields.name }],
          live_version: saves === 1 ? 1 : 2,
        },
      })
    })
    // Prompts answer publish with current_version, not version.
    ;(api.post as any).mockResolvedValue({ data: { id: 'p1', current_version: 2 } })
    renderPanel()

    const name = await screen.findByTestId('draft-field-name')
    expect(name).toHaveValue('Live name')
    expect(screen.getByTestId('draft-publish')).toBeDisabled()

    await user.clear(name)
    await user.type(name, 'Second version name')
    await user.click(screen.getByTestId('draft-save'))
    expect(await screen.findByText('Unpublished draft')).toBeInTheDocument()
    expect(screen.getByTestId('draft-publish')).toBeEnabled()

    await user.click(screen.getByTestId('draft-publish'))
    expect(await screen.findByText('Live version v2')).toBeInTheDocument()
    expect(screen.getByText('No draft')).toBeInTheDocument()
    // The editor keeps the published text, not the old live text.
    expect(screen.getByTestId('draft-field-name')).toHaveValue('Second version name')
    expect(screen.getByTestId('draft-publish')).toBeDisabled()

    // A second save after publishing enables Publish again.
    await user.clear(screen.getByTestId('draft-field-name'))
    await user.type(screen.getByTestId('draft-field-name'), 'Third version name')
    await user.click(screen.getByTestId('draft-save'))
    expect(await screen.findByText('Unpublished draft')).toBeInTheDocument()
    expect(screen.getByTestId('draft-publish')).toBeEnabled()
    expect(screen.getByTestId('draft-field-name')).toHaveValue('Third version name')
  })

  it('blocked eval gate needs an override reason and sends it', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockResolvedValue({
      data: {
        ...review,
        eval_gate: {
          status: 'blocked',
          reason: 'Pass rate dropped below the previous run.',
          latest_pass_rate: 0.5,
          previous_pass_rate: 0.9,
          failed_cases: ['refund flow', 'tone check'],
          eval_run_id: 'evalrun123',
        },
      },
    })
    renderPanel()
    const gate = await screen.findByTestId('eval-gate')
    expect(gate).toHaveTextContent('Eval gate: blocked')
    expect(gate).toHaveTextContent('latest pass rate 50% (was 90%)')
    expect(gate).toHaveTextContent('refund flow')
    expect(screen.getByTestId('draft-publish')).toBeDisabled()
    await user.type(screen.getByTestId('draft-override-reason'), 'Known flaky case, shipping anyway')
    expect(screen.getByTestId('draft-publish')).toBeEnabled()
    await user.click(screen.getByTestId('draft-publish'))
    await waitFor(() =>
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/agents/a1/draft/publish',
        { override_reason: 'Known flaky case, shipping anyway' },
      ),
    )
  })

  it('a 409 gate response shows the blocked state and override input', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            message: 'Eval gate blocked this publish.',
            gate: {
              status: 'blocked',
              reason: 'Latest eval run failed cases.',
              latest_pass_rate: 40,
              previous_pass_rate: 80,
              failed_cases: ['refund flow'],
              eval_run_id: 'evalrun999',
            },
          },
        },
      },
    })
    renderPanel()
    await user.click(await screen.findByTestId('draft-publish'))
    const gate = await screen.findByTestId('eval-gate')
    expect(gate).toHaveTextContent('Eval gate: blocked')
    expect(gate).toHaveTextContent('refund flow')
    expect(screen.getByTestId('draft-publish')).toBeDisabled()
    await user.type(screen.getByTestId('draft-override-reason'), 'Reviewed the failure')
    await user.click(screen.getByTestId('draft-publish'))
    await waitFor(() =>
      expect(api.post).toHaveBeenLastCalledWith(
        '/workspaces/ws1/agents/a1/draft/publish',
        { override_reason: 'Reviewed the failure' },
      ),
    )
  })

  it('no_evals gate explains publishing is not gated', async () => {
    ;(api.get as any).mockResolvedValue({
      data: { ...review, eval_gate: { status: 'no_evals', reason: null, latest_pass_rate: null, previous_pass_rate: null, failed_cases: [], eval_run_id: null } },
    })
    renderPanel()
    expect(await screen.findByTestId('eval-gate')).toHaveTextContent('no evals yet')
    expect(screen.getByTestId('draft-publish')).toBeEnabled()
    expect(screen.queryByTestId('draft-override-reason')).not.toBeInTheDocument()
  })
})
