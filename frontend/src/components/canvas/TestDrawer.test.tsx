import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import TestDrawer from './TestDrawer'
import type { WF } from '@/pages/WorkflowDetail'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const executeCanvasWorkflow = api.post as ReturnType<typeof vi.fn>
function mockRunOk() {
  executeCanvasWorkflow.mockImplementation((url: string) =>
    Promise.resolve({ data: url.endsWith('/execute') ? { id: 'exec-1' } : {} }))
}

const workflow = {
  id: 'wf-1',
  name: 'Test WF',
  status: 'draft',
  trigger_type: 'manual',
  trigger_config: null,
} as unknown as WF

function preflight(overrides: Record<string, unknown> = {}) {
  return {
    write_nodes: [],
    estimate_usd: 0.0016,
    budget: {
      monthly_limit_usd: 25,
      monthly_spent_usd: 1.5,
      monthly_remaining_usd: 23.5,
      daily_limit_usd: 5,
      daily_spent_usd: 0.2,
      daily_remaining_usd: 4.8,
      hard_limit: true,
      blocked: false,
    },
    blocked: false,
    block_reason: null,
    ...overrides,
  }
}

function renderDrawer(props: Record<string, unknown> = {}, client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={client}>
      <TestDrawer
        wsId="ws-1"
        workflow={workflow}
        lastInput={null}
        debug={null}
        onClose={() => {}}
        onRunStarted={() => {}}
        onClearDebug={() => {}}
        {...props}
      />
    </QueryClientProvider>,
  )
}

describe('TestDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('test-preflight')) return Promise.resolve({ data: preflight() })
      return Promise.resolve({ data: { fields: [] } })
    })
  })

  it('shows the pre-flight estimate and remaining budget', async () => {
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-preflight')).toHaveTextContent('Estimated cost: $0.0016')
    expect(screen.getByTestId('test-drawer-preflight')).toHaveTextContent('Daily remaining: $4.80')
    expect(screen.getByTestId('test-drawer-preflight')).toHaveTextContent('Monthly remaining: $23.50')
  })

  it('lists write nodes and keeps Run disabled until the one checkbox is ticked', async () => {
    ;(api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('test-preflight')) {
        return Promise.resolve({
          data: preflight({
            write_nodes: [{ node_id: 'd1', node_type: 'deliver', name: 'Notify', channel: 'slack' }],
          }),
        })
      }
      return Promise.resolve({ data: { fields: [] } })
    })
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-write-nodes')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-write-nodes')).toHaveTextContent('Notify')
    const run = screen.getByTestId('test-drawer-run')
    expect(run).toBeDisabled()
    await userEvent.click(screen.getByTestId('test-drawer-deliver-for-real'))
    expect(run).toBeEnabled()
    // Slack-only run: the box confirms the writes, but real delivery
    // stays off (test-target-or-skip), so the run never fires the
    // real webhook from a test.
    mockRunOk()
    await userEvent.click(run)
    await waitFor(() => expect(executeCanvasWorkflow).toHaveBeenCalled())
    expect(executeCanvasWorkflow).toHaveBeenCalledWith(
      expect.any(String), expect.objectContaining({ deliver_for_real: false }), expect.objectContaining({ timeout: 60_000 }),
    )
  })

  it('prefills the test inbox with the signed-in user email for email deliveries', async () => {
    ;(api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('test-preflight')) {
        return Promise.resolve({
          data: preflight({
            write_nodes: [{ node_id: 'd1', node_type: 'deliver', name: 'Email me', channel: 'email' }],
          }),
        })
      }
      if (url.includes('/auth/me')) return Promise.resolve({ data: { email: 'me@example.com' } })
      return Promise.resolve({ data: { fields: [] } })
    })
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-deliver-email')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-deliver-email')).toHaveValue('me@example.com')
    // Still blocked until the single checkbox is ticked.
    expect(screen.getByTestId('test-drawer-run')).toBeDisabled()
    await userEvent.click(screen.getByTestId('test-drawer-deliver-for-real'))
    expect(screen.getByTestId('test-drawer-run')).toBeEnabled()
    // Email run: the box sends for real, to the prefilled inbox.
    mockRunOk()
    await userEvent.click(screen.getByTestId('test-drawer-run'))
    await waitFor(() => expect(executeCanvasWorkflow).toHaveBeenCalled())
    expect(executeCanvasWorkflow).toHaveBeenCalledWith(
      expect.any(String), expect.objectContaining({ deliver_for_real: true, deliver_email_to: 'me@example.com' }), expect.anything(),
    )
  })

  it('disables Run with the block reason when the preflight is blocked', async () => {
    ;(api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('test-preflight')) {
        return Promise.resolve({
          data: preflight({
            blocked: true,
            block_reason: 'This test run would exceed the daily budget ($5.00).',
          }),
        })
      }
      return Promise.resolve({ data: { fields: [] } })
    })
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-preflight')).toHaveTextContent(
      'This test run would exceed the daily budget ($5.00).',
    )
    expect(screen.getByTestId('test-drawer-run')).toBeDisabled()
  })

  it('shows the debug banner and pins the failed input when debugging', async () => {
    renderDrawer({
      debug: { executionId: 'exec-abcdef123456', input: { topic: 'c7 debug' } },
    })
    await waitFor(() => expect(screen.getByTestId('test-drawer-debug-banner')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-debug-banner')).toHaveTextContent('Debugging failed run')
    expect(screen.getByTestId('test-drawer-input')).toHaveValue(
      JSON.stringify({ topic: 'c7 debug' }, null, 2),
    )
  })

  it('defaults to text mode and wraps plain text as { input } on run', async () => {
    const user = userEvent.setup()
    mockRunOk()
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-input-mode-text')).toHaveAttribute('aria-pressed', 'true')
    await user.type(screen.getByTestId('test-drawer-input'), 'Customer asks for a refund')
    await user.click(screen.getByTestId('test-drawer-run'))
    await waitFor(() => expect(executeCanvasWorkflow).toHaveBeenCalled())
    expect(executeCanvasWorkflow).toHaveBeenCalledWith(
      expect.any(String), expect.objectContaining({ input_data: { input: 'Customer asks for a refund' } }), expect.anything(),
    )
  })

  it('a started test run lands in the executions cache at once (#532)', async () => {
    const user = userEvent.setup()
    mockRunOk()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    client.setQueryData(['wf-executions', 'wf-1'], [])
    renderDrawer({}, client)
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    await user.type(screen.getByTestId('test-drawer-input'), 'hello')
    await user.click(screen.getByTestId('test-drawer-run'))
    await waitFor(() => {
      const rows = client.getQueryData<Array<{ id: string; status: string }>>(['wf-executions', 'wf-1'])
      expect(rows?.[0]?.id).toBe('exec-1')
    })
  })

  it('JSON mode still sends the object as-is', async () => {
    const user = userEvent.setup()
    mockRunOk()
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    await user.click(screen.getByTestId('test-drawer-input-mode-json'))
    const input = screen.getByTestId('test-drawer-input')
    expect(input).toHaveValue('{}')
    // userEvent.type parses {…} as key descriptors, so set JSON text
    // with a plain change event instead.
    fireEvent.change(input, { target: { value: '{"topic": "billing"}' } })
    await user.click(screen.getByTestId('test-drawer-run'))
    await waitFor(() => expect(executeCanvasWorkflow).toHaveBeenCalled())
    expect(executeCanvasWorkflow).toHaveBeenCalledWith(
      expect.any(String), expect.objectContaining({ input_data: { topic: 'billing' } }), expect.anything(),
    )
  })

  it('switching between Text and JSON keeps the message', async () => {
    const user = userEvent.setup()
    renderDrawer()
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    await user.type(screen.getByTestId('test-drawer-input'), 'hello there')
    await user.click(screen.getByTestId('test-drawer-input-mode-json'))
    expect(screen.getByTestId('test-drawer-input')).toHaveValue(
      JSON.stringify({ input: 'hello there' }, null, 2),
    )
    await user.click(screen.getByTestId('test-drawer-input-mode-text'))
    expect(screen.getByTestId('test-drawer-input')).toHaveValue('hello there')
  })

  it('prefills text mode from a sample that is just an input string', async () => {
    renderDrawer({
      workflow: {
        ...workflow,
        trigger_config: { sample_input: { input: 'sample ticket' } },
      },
    })
    await waitFor(() => expect(screen.getByTestId('test-drawer-preflight')).toBeInTheDocument())
    expect(screen.getByTestId('test-drawer-input-mode-text')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('test-drawer-input')).toHaveValue('sample ticket')
  })
})

describe('TestDrawer read-only (guest/viewer)', () => {
  it('disables run and input, keeps close live', async () => {
    vi.clearAllMocks()
    ;(api.get as ReturnType<typeof vi.fn>).mockImplementation((url: string) => {
      if (url.includes('test-preflight')) return Promise.resolve({ data: preflight() })
      return Promise.resolve({ data: { fields: [] } })
    })
    const onClose = vi.fn()
    renderDrawer({ readOnly: true, onClose })
    expect(screen.getByTestId('test-drawer-run')).toBeDisabled()
    expect(screen.getByTestId('test-drawer-input')).toBeDisabled()
    expect(screen.getByText(/Read-only\. Sign in/)).toBeInTheDocument()
    const close = screen.getByRole('button', { name: 'Close test drawer' })
    expect(close).not.toBeDisabled()
    fireEvent.click(close)
    expect(onClose).toHaveBeenCalled()
    expect(executeCanvasWorkflow).not.toHaveBeenCalled()
  })
})
