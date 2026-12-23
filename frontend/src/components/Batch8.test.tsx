import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import GithubLink from './GithubLink'
import RunReceipts from './RunReceipts'
import AgentSkills, { AgentCompare, agentDiffRows } from './AgentSkills'
import StateVariables from './StateVariables'
import type { PublicRun } from './RunList'

vi.mock('@/services/api', () => ({
  default: {
    get: vi.fn(async () => ({
      data: [{
        id: 'skill-1', name: 'Researcher skill',
        model_name: 'mistral-large', source_agent_name: 'Researcher',
        tool_ids: ['t1'], example_input: 'Find pricing',
      }],
    })),
    post: vi.fn(async () => ({ data: { id: 'agent-9', name: 'Researcher skill' } })),
    patch: vi.fn(async () => ({ data: {} })),
    delete: vi.fn(async () => ({ data: null })),
  },
}))

import api from '@/services/api'

function withQuery(ui: React.ReactNode) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <MemoryRouter>
      <QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('GithubLink', () => {
  it('links to the AgentOS repo with an accessible name', () => {
    render(<GithubLink />)
    const link = screen.getByRole('link', { name: 'AgentOS on GitHub' })
    expect(link).toHaveAttribute('href', 'https://github.com/bunnysayzz/AgentOS')
    expect(link).toHaveAttribute('target', '_blank')
  })
})

describe('RunReceipts', () => {
  const run: PublicRun = {
    run_id: 'r1',
    status: 'completed',
    receipts: {
      tools_used: [{ tool: 'web-search', status: 'completed', seq: 2, duration_ms: 300 }],
      citations: [{ n: 1, document_name: 'Guide', heading: 'Pricing' }],
      model: 'mistral-large',
      provider: 'mistral',
      prompt_tokens: 10,
      completion_tokens: 5,
      total_tokens: 15,
      cost_usd: 0.001,
      duration_ms: 1200,
      output_validation: { checked: true, valid: false, problems: ['$ is missing required field \'answer\''], retries: 2 },
    },
  }

  it('shows tools, citations, model, tokens, cost and failed validation', () => {
    render(<RunReceipts run={run} />)
    expect(screen.getByTestId('run-receipts')).toBeInTheDocument()
    expect(screen.getByText('web-search')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'trace step 2' }))
      .toHaveAttribute('href', '#run-step-2')
    expect(screen.getByText(/\[1\] Guide, Pricing/)).toBeInTheDocument()
    expect(screen.getByText(/mistral-large \(mistral\)/)).toBeInTheDocument()
    expect(screen.getByText(/15/)).toBeInTheDocument()
    expect(screen.getByTestId('output-validation'))
      .toHaveTextContent('Output failed the agent output schema')
  })

  it('says not recorded instead of inventing numbers', () => {
    render(<RunReceipts run={{
      run_id: 'r2', status: 'completed',
      receipts: { tools_used: [], citations: null, model: null,
        total_tokens: null, cost_usd: null, duration_ms: null },
    }} />)
    expect(screen.getAllByText('not recorded').length).toBeGreaterThan(2)
    expect(screen.getByText('No tool calls recorded for this run.')).toBeInTheDocument()
    expect(screen.getByText('No knowledge citations recorded for this run.')).toBeInTheDocument()
  })
})

describe('AgentSkills and compare', () => {
  it('lists skills and creates an agent from one', async () => {
    withQuery(<AgentSkills wsId="ws1" isGuest={false} />)
    expect(await screen.findByText('Researcher skill')).toBeInTheDocument()
    expect(screen.getByText(/Worked on: Find pricing/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Create agent' }))
    await waitFor(() => expect(api.post).toHaveBeenCalledWith(
      '/workspaces/ws1/skills/skill-1/create-agent', {}))
  })

  it('diff rows mark changed fields only', () => {
    const rows = agentDiffRows(
      { id: 'a', name: 'A', model_name: 'm1', tool_ids: ['t1'],
        config: { guardrails: { approval_mode: 'destructive' } } },
      { id: 'b', name: 'B', model_name: 'm2', tool_ids: ['t1'],
        config: { guardrails: { approval_mode: 'all' } } },
    )
    expect(rows.find((r) => r.field === 'Model')?.changed).toBe(true)
    expect(rows.find((r) => r.field === 'Tools')?.changed).toBe(false)
    expect(rows.find((r) => r.field === 'Approval mode')?.changed).toBe(true)
  })

  it('compare table renders both agents', () => {
    render(<AgentCompare agents={[
      { id: 'a', name: 'Alpha', model_name: 'm1' },
      { id: 'b', name: 'Beta', model_name: 'm2' },
    ]} />)
    expect(screen.getByTestId('agent-compare')).toBeInTheDocument()
    expect(screen.getByText(/fields differ/)).toBeInTheDocument()
  })
})

describe('StateVariables', () => {
  it('adds a typed variable and saves it into the dag', async () => {
    withQuery(<StateVariables wsId="ws1" workflow={{
      id: 'wf1',
      dag_definition: { nodes: [], edges: [], state_keys: [{ key: 'stage', type: 'string' }] },
    }} />)
    expect(screen.getByDisplayValue('stage')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Add variable/ }))
    fireEvent.change(screen.getByLabelText('State variable 2 name'),
      { target: { value: 'count' } })
    fireEvent.change(screen.getByLabelText('State variable 2 type'),
      { target: { value: 'number' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save state variables' }))
    await waitFor(() => expect(api.patch).toHaveBeenCalledWith(
      '/workspaces/ws1/workflows/wf1',
      { dag_definition: { nodes: [], edges: [], state_keys: [
        { key: 'stage', type: 'string' },
        { key: 'count', type: 'number' },
      ] } },
    ))
  })

  it('rejects duplicate names before saving', async () => {
    withQuery(<StateVariables wsId="ws1" workflow={{
      id: 'wf1',
      dag_definition: { state_keys: [
        { key: 'stage', type: 'string' },
        { key: 'stage', type: 'number' },
      ] },
    }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Save state variables' }))
    expect(await screen.findByRole('alert'))
      .toHaveTextContent('Duplicate state variable: stage')
  })
})
