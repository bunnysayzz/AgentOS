import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import Connectors from './Connectors'
import ConfirmDialog from '@/components/ConfirmDialog'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'
import { useConfirmStore } from '@/stores/confirmStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), delete: vi.fn(), patch: vi.fn(), put: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

const CATALOG = {
  connectors: [
    {
      id: 'slack',
      name: 'Slack',
      description: 'Read channels and post messages.',
      category: 'chat',
      auth_type: 'api_key',
      auth_fields: [
        {
          key: 'bot_token',
          label: 'Bot token',
          type: 'password',
          required: true,
          help: 'From your Slack app settings.',
        },
      ],
      actions: [
        {
          name: 'list_channels',
          description: 'List channels in the workspace.',
          params_schema: {
            type: 'object',
            properties: { limit: { type: 'integer', description: 'How many to list.' } },
          },
          write: false,
        },
        {
          name: 'post_message',
          description: 'Post a message to a channel.',
          params_schema: {
            type: 'object',
            properties: {
              channel: { type: 'string' },
              text: { type: 'string' },
              urgent: { type: 'boolean' },
            },
            required: ['channel', 'text'],
          },
          write: true,
        },
      ],
      connected: true,
      oauth: { supported: true, configured: true, source: 'settings', client_id_hint: '…1234', env: ['AGENTOS_CONNECTOR_SLACK_CLIENT_ID', 'AGENTOS_CONNECTOR_SLACK_CLIENT_SECRET'], redirect_uri: 'https://host.example/api/v1/connectors/oauth/callback' },
      connections: [
        { id: 'conn-1', name: 'Work Slack', status: 'connected', auth_method: 'oauth', account_label: 'Team A', owner_user_id: 'u1', created_at: '2026-12-01T00:00:00Z' },
      ],
    },
    {
      id: 'github',
      name: 'GitHub',
      description: 'Read repos and issues.',
      category: 'dev',
      auth_type: 'api_key',
      auth_fields: [
        {
          key: 'api_key',
          label: 'API key',
          type: 'password',
          required: true,
          help: 'A personal access token works.',
        },
        { key: 'org', label: 'Organization', type: 'text', required: false, help: '' },
      ],
      actions: [
        {
          name: 'list_issues',
          description: 'List open issues.',
          params_schema: { type: 'object', properties: {} },
          write: false,
        },
      ],
      connected: false,
      oauth: { supported: true, configured: false, source: null, env: ['AGENTOS_CONNECTOR_GITHUB_CLIENT_ID', 'AGENTOS_CONNECTOR_GITHUB_CLIENT_SECRET'], redirect_uri: 'https://host.example/api/v1/connectors/oauth/callback' },
      connections: [],
    },
  ],
}

function renderConnectors() {
  return render(
    <MemoryRouter initialEntries={['/connectors']}>
      <QueryClientProvider client={queryClient}>
        <Connectors />
        <ConfirmDialog />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('Connectors page', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws1' })
    useAuthStore.setState({
      isAuthenticated: true,
      user: { id: 'u1', email: 'a@b.c', name: 'A', isSuperuser: true } as never,
    })
    useConfirmStore.setState({ options: null, isOpen: false, loading: false })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/connectors') return Promise.resolve({ data: CATALOG })
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
  })

  it('renders slim brand cards: logo, name, status, Connect only', async () => {
    renderConnectors()
    expect(await screen.findByText('Slack')).toBeInTheDocument()
    expect(screen.getByText('GitHub')).toBeInTheDocument()
    expect(screen.getByTestId('connector-logo-slack')).toBeInTheDocument()
    expect(screen.getByTestId('connector-logo-github')).toBeInTheDocument()
    expect(screen.getByText('Connected')).toBeInTheDocument()
    expect(screen.getByText('Team A')).toBeInTheDocument()
    // Kam text: no description paragraph, no action list on the card.
    expect(screen.queryByText('Read channels and post messages.')).not.toBeInTheDocument()
    expect(screen.queryByText('list_channels')).not.toBeInTheDocument()
    expect(api.get).toHaveBeenCalledWith('/workspaces/ws1/connectors')
  })

  it('WhatsApp card shows approval-gated wording, not full description (#462)', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/connectors') {
        return Promise.resolve({ data: { connectors: [{
          id: 'whatsapp', name: 'WhatsApp',
          description: 'Send WhatsApp messages through the official Meta Cloud API. Sends are approval-gated: an agent must get approval before a message goes out.',
          category: 'communication', auth_type: 'token', auth_fields: [], actions: [],
          connected: false, oauth: { supported: false, configured: false }, connections: [],
        }] } })
      }
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    renderConnectors()
    expect(await screen.findByText('WhatsApp')).toBeInTheDocument()
    expect(screen.getByText(/sends are approval-gated/i)).toBeInTheDocument()
    expect(screen.queryByText(/official Meta Cloud API/)).not.toBeInTheDocument()
  })

  it('not set up card says so plainly and keeps own-key fallback', async () => {
    renderConnectors()
    expect(await screen.findByText('Not set up')).toBeInTheDocument()
    expect(screen.getByText(/AGENTOS_CONNECTOR_GITHUB_CLIENT_ID/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Connect with own key' })).toBeInTheDocument()
  })

  it('one-click Connect starts oauth and hands off to the provider', async () => {
    const user = userEvent.setup()
    const assign = vi.fn()
    Object.defineProperty(window, 'location', {
      value: { ...window.location, assign },
      writable: true,
    })
    ;(api.post as any).mockResolvedValue({
      data: { authorize_url: 'https://slack.com/oauth/v2/authorize?state=x' },
    })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Connect another' }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/connectors/slack/oauth/start', {},
      )
      expect(assign).toHaveBeenCalledWith(
        'https://slack.com/oauth/v2/authorize?state=x',
      )
    })
  })

  it('host setup saves the app once and clears the secret', async () => {
    const user = userEvent.setup()
    ;(api.put as any).mockResolvedValue({ data: { configured: true } })
    renderConnectors()
    await user.click(await screen.findByTestId('host-setup-toggle'))
    const idField = screen.getByLabelText('GitHub client ID')
    const secretField = screen.getByLabelText('GitHub client secret')
    expect(secretField).toHaveAttribute('type', 'password')
    expect(screen.getAllByText(/Redirect URI:/).length).toBeGreaterThan(0)
    await user.type(idField, 'host-id')
    await user.type(secretField, 'host-secret')
    const saveButtons = screen.getAllByRole('button', { name: 'Save' })
    await user.click(saveButtons[saveButtons.length - 1])
    await waitFor(() => {
      expect(api.put).toHaveBeenCalledWith('/connectors/oauth/apps/github', {
        client_id: 'host-id', client_secret: 'host-secret',
      })
      expect(secretField).toHaveValue('')
    })
  })

  it('search narrows the catalog', async () => {
    const user = userEvent.setup()
    renderConnectors()
    await screen.findByText('Slack')
    await user.type(screen.getByLabelText('Search connectors'), 'github')
    expect(screen.queryByText('Slack')).not.toBeInTheDocument()
    expect(screen.getByText('GitHub')).toBeInTheDocument()
  })

  it('connect flow renders auth fields masked and submits credentials', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { id: 'conn-2' } })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Connect with own key' }))
    const keyField = screen.getByLabelText(/API key/)
    expect(keyField).toHaveAttribute('type', 'password')
    expect(screen.getByText('A personal access token works.')).toBeInTheDocument()
    await user.type(screen.getByLabelText(/Connection name/), 'My GitHub')
    await user.type(keyField, 'test-token-value')
    await user.click(screen.getByRole('button', { name: 'Connect' }))
    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith(
        '/workspaces/ws1/connectors/github/connect',
        { name: 'My GitHub', credentials: { api_key: 'test-token-value' } },
      )
    })
    // Modal closes on success and the catalog refetches.
    await waitFor(() => {
      expect(screen.queryByLabelText(/API key/)).not.toBeInTheDocument()
    })
  })

  it('connect flow shows the server error and keeps the form open', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockRejectedValue({
      response: { data: { detail: 'That key was rejected.' } },
    })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Connect with own key' }))
    await user.type(screen.getByLabelText(/API key/), 'bad-token')
    await user.click(screen.getByRole('button', { name: 'Connect' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('That key was rejected.')
    expect(screen.getByLabelText(/API key/)).toBeInTheDocument()
  })

  it('connect flow blocks submit when a required field is empty', async () => {
    const user = userEvent.setup()
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Connect with own key' }))
    await user.click(screen.getByRole('button', { name: 'Connect' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('API key is required.')
    expect(api.post).not.toHaveBeenCalled()
  })

  it('test connection posts and shows the result detail', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ok: true, detail: 'Slack answered as my-bot.' } })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Test' }))
    expect(await screen.findByText('Slack answered as my-bot.')).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/connectors/connections/conn-1/test',
      {},
    )
  })

  it('disconnect asks first, then deletes the connection', async () => {
    const user = userEvent.setup()
    ;(api.delete as any).mockResolvedValue({ data: {} })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: 'Disconnect' }))
    expect(await screen.findByText(/will lose access to Slack/)).toBeInTheDocument()
    expect(api.delete).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Yes, disconnect' }))
    await waitFor(() => {
      expect(api.delete).toHaveBeenCalledWith(
        '/workspaces/ws1/connectors/connections/conn-1',
      )
    })
  })

  it('try action builds params from the schema and shows the result JSON', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ok: true, result: { ts: '123.45' } } })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: /Try/ }))
    await user.selectOptions(screen.getByLabelText('Action'), 'post_message')
    expect(screen.getByText(/Write action\. Running this/)).toBeInTheDocument()
    await user.type(screen.getByLabelText(/channel/), '#general')
    await user.type(screen.getByLabelText(/text/), 'hello team')
    await user.selectOptions(screen.getByLabelText(/urgent/), 'true')
    await user.click(screen.getByRole('button', { name: /Run action/ }))
    // Write actions confirm first, then send approved=true.
    await user.click(await screen.findByRole('button', { name: /Yes, run it/ }))
    expect(await screen.findByText(/"ts": "123.45"/)).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/connectors/connections/conn-1/actions/post_message',
      { params: { channel: '#general', text: 'hello team', urgent: true }, approved: true },
    )
  })

  it('try action sends number params as numbers and validates required fields', async () => {
    const user = userEvent.setup()
    ;(api.post as any).mockResolvedValue({ data: { ok: true, result: ['general'] } })
    renderConnectors()
    await user.click(await screen.findByRole('button', { name: /Try/ }))
    // First action is the read one, with an optional integer param.
    expect(screen.queryByText(/Write action\. Running this/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText(/limit/), '25')
    await user.click(screen.getByRole('button', { name: /Run action/ }))
    expect(await screen.findByText(/"general"/)).toBeInTheDocument()
    expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/connectors/connections/conn-1/actions/list_channels',
      { params: { limit: 25 }, approved: false },
    )
    // Switching to the write action and running empty names the gap.
    await user.selectOptions(screen.getByLabelText('Action'), 'post_message')
    await user.click(screen.getByRole('button', { name: /Run action/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('"channel" is required.')
  })

  it('shows an error card with retry when the catalog fails to load', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url === '/workspaces/ws1/connectors') return Promise.reject(new Error('down'))
      if (url === '/workspaces/ws1') return Promise.resolve({ data: { role: 'owner' } })
      return Promise.resolve({ data: [] })
    })
    renderConnectors()
    expect(await screen.findByText('Could not load connectors')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Try again/ })).toBeInTheDocument()
  })

  it('guests see the catalog but get a sign-in link instead of connect', async () => {
    useAuthStore.setState({ isAuthenticated: false, user: null })
    renderConnectors()
    expect(await screen.findByText('Slack')).toBeInTheDocument()
    const links = screen.getAllByRole('link', { name: /Sign in to connect/ })
    expect(links.length).toBe(2)
    expect(links[0]).toHaveAttribute(
      'href',
      '/login?next=/connectors&reason=Connecting+apps+needs+an+account',
    )
    expect(screen.queryByRole('button', { name: 'Test' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Disconnect' })).not.toBeInTheDocument()
  })
})
