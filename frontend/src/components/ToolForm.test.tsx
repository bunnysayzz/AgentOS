import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import ToolForm from './ToolForm'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

const SERVERS = [
  {
    id: 'srv-1',
    name: 'Fake Search',
    tools: [
      {
        name: 'search',
        description: 'Search the web',
        inputSchema: { type: 'object', properties: { q: { type: 'string' } }, required: ['q'] },
      },
    ],
  },
]

function renderForm(props: Partial<React.ComponentProps<typeof ToolForm>> = {}) {
  const onSubmit = vi.fn()
  const onClose = vi.fn()
  const utils = render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <ToolForm wsId="ws1" submitting={false} onSubmit={onSubmit} onClose={onClose} {...props} />
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return { ...utils, onSubmit, onClose }
}

describe('ToolForm', () => {
  beforeEach(() => {
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/mcp-servers')) return Promise.resolve({ data: SERVERS })
      return Promise.resolve({ data: [] })
    })
  })

  it('renders the HTTP fields by default', () => {
    renderForm()
    expect(screen.getByText('HTTP API')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('https://api.example.com')).toBeInTheDocument()
    expect(screen.getByPlaceholderText('/users/{user_id}')).toBeInTheDocument()
    expect(screen.getByText('+ Add field')).toBeInTheDocument()
  })

  it('has no slug field: the slug is made from the name', () => {
    renderForm()
    expect(screen.queryByText('Slug')).not.toBeInTheDocument()
    expect(screen.queryByPlaceholderText('my-tool')).not.toBeInTheDocument()
  })

  it('hides timeout, headers and body template behind Advanced', async () => {
    const user = userEvent.setup()
    renderForm()
    expect(screen.queryByText('Timeout (seconds)')).not.toBeInTheDocument()
    expect(screen.queryByText('Headers')).not.toBeInTheDocument()
    expect(screen.queryByText('Body template (JSON, optional)')).not.toBeInTheDocument()
    expect(screen.queryByText('Advanced: edit JSON')).not.toBeInTheDocument()
    await user.click(screen.getByText('Advanced: timeout, headers, body template'))
    expect(screen.getByText('Timeout (seconds)')).toBeInTheDocument()
    expect(screen.getByText('Headers')).toBeInTheDocument()
    expect(screen.getByText('Body template (JSON, optional)')).toBeInTheDocument()
    expect(screen.getByText('Advanced: edit JSON')).toBeInTheDocument()
  })

  it('submits an HTTP tool with the schema-builder field in the payload', async () => {
    const user = userEvent.setup()
    const { onSubmit } = renderForm()
    await user.type(screen.getByPlaceholderText('My Tool'), 'Echo Tool')
    await user.type(screen.getByPlaceholderText('https://api.example.com'), 'https://api.example.com')
    const templateInput = screen.getByPlaceholderText('/users/{user_id}')
    await user.click(templateInput)
    await user.paste('/echo/{word}')
    await user.click(screen.getByText('+ Add field'))
    await user.type(screen.getByPlaceholderText('field name'), 'word')
    await user.click(screen.getByText('Create tool'))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    const payload = onSubmit.mock.calls[0][0]
    expect(payload.tool_type).toBe('http')
    expect(payload.source).toBe('https://api.example.com')
    expect(payload.parameters.url_template).toBe('/echo/{word}')
    expect(payload.parameters.method).toBe('GET')
    expect(payload.schema_definition.properties.word).toEqual({ type: 'string' })
    expect(payload.slug).toBe('echo-tool')
  }, 30000)

  it('refuses to submit an HTTP tool with no base URL', async () => {
    const user = userEvent.setup()
    const { onSubmit } = renderForm()
    await user.type(screen.getByPlaceholderText('My Tool'), 'Echo Tool')
    await user.click(screen.getByText('Create tool'))
    expect(await screen.findByText('Base URL is required for an HTTP tool.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  }, 30000)

  it('shows the MCP server and tool pickers on the MCP tab', async () => {
    const user = userEvent.setup()
    renderForm()
    await user.click(screen.getByText('MCP server tool'))
    expect(await screen.findByText('MCP server')).toBeInTheDocument()
    expect(screen.getByText('Fake Search (1 tools)')).toBeInTheDocument()
  })

  it('with no MCP servers, links to the MCP page instead of dead-ending', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/mcp-servers')) return Promise.resolve({ data: [] })
      return Promise.resolve({ data: [] })
    })
    renderForm()
    await user.click(screen.getByText('MCP server tool'))
    const link = await screen.findByRole('link', { name: /Add a server on the MCP page/ })
    expect(link).toHaveAttribute('href', '/mcp')
  })

  it('the auth section offers a secrets picker that fills the ref', async () => {
    const user = userEvent.setup()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/mcp-servers')) return Promise.resolve({ data: SERVERS })
      if (url.includes('/secrets')) return Promise.resolve({ data: [{ id: 's1', name: 'My API Key', slug: 'MY_API_KEY' }] })
      return Promise.resolve({ data: [] })
    })
    renderForm()
    await user.type(screen.getByPlaceholderText('My Tool'), 'Echo Tool')
    await user.type(screen.getByPlaceholderText('https://api.example.com'), 'https://api.example.com')
    const authSelect = screen.getByLabelText('Auth')
    await user.selectOptions(authSelect, 'bearer')
    const picker = await screen.findByLabelText('Or pick a saved secret')
    await user.selectOptions(picker, 'MY_API_KEY')
    expect(screen.getByDisplayValue('{{secrets.MY_API_KEY}}')).toBeInTheDocument()
  })

  it('submits an MCP binding with the server tool schema', async () => {
    const user = userEvent.setup()
    const { onSubmit } = renderForm()
    await user.click(screen.getByText('MCP server tool'))
    const serverSelect = await screen.findByLabelText('MCP server')
    await user.selectOptions(serverSelect, 'srv-1')
    const toolSelect = await screen.findByLabelText('Tool on this server')
    await user.selectOptions(toolSelect, 'search')
    await user.click(screen.getByText('Create tool'))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    const payload = onSubmit.mock.calls[0][0]
    expect(payload.tool_type).toBe('mcp')
    expect(payload.parameters).toEqual({
      mcp_server_id: 'srv-1',
      mcp_tool_name: 'search',
      mcp_server_name: 'Fake Search',
    })
    expect(payload.schema_definition.parameters.properties.q).toEqual({ type: 'string' })
    expect(payload.slug).toBe('search')
  }, 30000)

  it('prefills the form when editing an HTTP tool', () => {
    renderForm({
      initial: {
        id: 't1',
        name: 'Echo Tool',
        slug: 'echo-tool',
        description: 'Echoes.',
        tool_type: 'http',
        source: 'https://api.example.com',
        schema_definition: {
          type: 'object',
          properties: { word: { type: 'string' } },
          required: ['word'],
        },
        parameters: { url_template: '/echo/{word}', method: 'GET', headers: {}, timeout_seconds: 30 },
        auth_type: 'none',
        has_auth_config: false,
        is_active: true,
      },
    })
    expect(screen.getByText('Edit Tool')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Echo Tool')).toBeInTheDocument()
    expect(screen.getByDisplayValue('https://api.example.com')).toBeInTheDocument()
    expect(screen.getByDisplayValue('/echo/{word}')).toBeInTheDocument()
    expect(screen.getByDisplayValue('word')).toBeInTheDocument()
    expect(screen.getByText('Save changes')).toBeInTheDocument()
  })

  it('python example fills code, allowlist, fields and test data in one click', async () => {
    const user = userEvent.setup()
    renderForm()
    await user.click(screen.getByRole('tab', { name: 'Python code' }))
    await user.click(screen.getByText('Currency rate (real API)'))
    expect(screen.getByDisplayValue('Currency Rate (Python)')).toBeInTheDocument()
    expect((screen.getByLabelText('Python code') as HTMLTextAreaElement).value)
      .toContain('api.frankfurter.dev')
    expect(screen.getByDisplayValue('api.frankfurter.dev')).toBeInTheDocument()
    expect(screen.getByDisplayValue('base')).toBeInTheDocument()
    expect((screen.getByLabelText('Test arguments (JSON)') as HTMLInputElement).value)
      .toContain('"INR"')
    expect(screen.getByText('Fill from code')).toBeInTheDocument()
  })
})
