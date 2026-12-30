import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import IaC from './IaC'
import { useWorkspaceStore } from '@/stores/workspaceStore'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn() },
}))

import api from '@/services/api'

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})

function renderPage() {
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>
        <IaC />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('IaC', () => {
  beforeEach(() => {
    useWorkspaceStore.setState({ selectedWorkspaceId: 'ws-1' })
    queryClient.clear()
    vi.clearAllMocks()
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/iac/export')) {
        return Promise.resolve({
          data: {
            agentos_version: '1.0',
            exported_at: '2026-08-15T00:00:00Z',
            workspace_id: 'ws-1',
            resources: { agents: [], workflows: [], prompts: [], tools: [] },
            summary: { agents: 0, workflows: 0, prompts: 0, tools: 0 },
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
  })

  it('renders the page with export and import panels', async () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Infrastructure as Code')
    expect(screen.getByText('Export Workspace')).toBeInTheDocument()
    expect(screen.getByText('Import Manifest')).toBeInTheDocument()
  })

  it('shows stripped secrets and references on export', async () => {
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/iac/export')) {
        return Promise.resolve({
          data: {
            agentos_version: '1.0',
            exported_at: '2026-08-15T00:00:00Z',
            workspace_id: 'ws-1',
            resources: { agents: [], workflows: [], prompts: [], tools: [] },
            summary: { agents: 1, workflows: 0, prompts: 0, tools: 0 },
            secrets_stripped: [{ path: 'agents[0].config', field: 'api_key' }],
            references: [{ kind: 'agent', name: 'Researcher', ref: 'tool:search' }],
          },
        })
      }
      return Promise.resolve({ data: [] })
    })
    renderPage()
    expect(await screen.findByTestId('iac-secrets-stripped')).toHaveTextContent('1 secret stripped')
    expect(screen.getByText(/agents\[0\]\.config · api_key/)).toBeInTheDocument()
    expect(screen.getByTestId('iac-references')).toHaveTextContent('agent Researcher')
    expect(screen.getByTestId('iac-references')).toHaveTextContent('tool:search')
  })

  it('reports broken refs, stripped secrets and warnings after a dry run', async () => {
    ;(api.post as any).mockResolvedValue({
      data: {
        success: true,
        dry_run: true,
        would_import: { agents: 1, workflows: 0, prompts: 0, tools: 0 },
        broken_refs: [{ kind: 'agent', name: 'Researcher', ref: 'tool:missing', reason: 'tool not in manifest or workspace' }],
        secrets_stripped: [{ path: 'tools[0].auth', field: 'token' }],
        warnings: ['Agent Researcher references a prompt that will be recreated'],
      },
    })
    renderPage()
    fireEvent.click(await screen.findByRole('button', { name: /^import$/i }))
    expect(await screen.findByTestId('iac-broken-refs')).toHaveTextContent('1 broken reference')
    expect(screen.getByTestId('iac-broken-refs')).toHaveTextContent('tool not in manifest or workspace')
    expect(screen.getByTestId('iac-secrets-stripped')).toHaveTextContent('tools[0].auth')
    expect(screen.getByTestId('iac-warnings')).toHaveTextContent('prompt that will be recreated')
    expect(screen.getByTestId('iac-unpublished-note')).toHaveTextContent('lands items unpublished')
  })

  it('notes imported items land unpublished after a real import', async () => {
    ;(api.post as any).mockResolvedValue({
      data: {
        success: true,
        dry_run: false,
        imported: { agents: 1, workflows: 0, prompts: 0, tools: 0 },
        broken_refs: [],
        secrets_stripped: [],
        warnings: [],
      },
    })
    renderPage()
    fireEvent.click(await screen.findByLabelText(/dry run/i))
    fireEvent.click(screen.getByRole('button', { name: /^import$/i }))
    expect(await screen.findByTestId('iac-unpublished-note')).toHaveTextContent(
      'Imported items land unpublished',
    )
  })

  it('shows Loading export while loading, never No resources, then counts (#523)', async () => {
    let resolveExport!: (v: unknown) => void
    ;(api.get as any).mockImplementation((url: string) => {
      if (url.includes('/iac/export')) return new Promise((resolve) => { resolveExport = resolve })
      return Promise.resolve({ data: [] })
    })
    renderPage()
    expect(await screen.findByTestId('iac-export-loading')).toHaveTextContent('Loading export')
    expect(screen.queryByText(/No resources to export/)).not.toBeInTheDocument()
    resolveExport({
      data: {
        agentos_version: '1.0',
        exported_at: '2026-08-15T00:00:00Z',
        workspace_id: 'ws-1',
        resources: { agents: [{ name: 'A' }], workflows: [], prompts: [], tools: [] },
        summary: { agents: 1, workflows: 0, prompts: 0, tools: 0 },
      },
    })
    expect(await screen.findByText('Agents')).toBeInTheDocument()
    expect(screen.queryByTestId('iac-export-loading')).not.toBeInTheDocument()
    expect(screen.queryByText(/No resources to export/)).not.toBeInTheDocument()
  })
})
