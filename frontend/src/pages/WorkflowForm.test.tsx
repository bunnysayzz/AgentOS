import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WorkflowForm from './WorkflowForm'

vi.mock('@/services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import api from '@/services/api'

const FORM = {
  workflow_id: 'wf-1',
  workflow_name: 'Intake',
  fields: [
    { name: 'email', type: 'email', required: true },
    { name: 'topic', type: 'text', required: false },
    { name: 'size', type: 'select', required: false, options: ['small', 'large'] },
  ],
}

function renderForm() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MemoryRouter initialEntries={['/workflows/wf-1/form']}>
      <QueryClientProvider client={queryClient}>
        <Routes>
          <Route path="/workflows/:id/form" element={<WorkflowForm />} />
        </Routes>
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

describe('WorkflowForm', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders the public form fields and submits the values', async () => {
    ;(api.get as any).mockResolvedValue({ data: FORM })
    ;(api.post as any).mockResolvedValue({ data: { status: 'accepted', execution_id: 'e1' } })
    renderForm()

    expect(await screen.findByText('Intake')).toBeInTheDocument()
    expect(screen.getByTestId('form-field-email')).toBeInTheDocument()
    expect(screen.getByTestId('form-field-topic')).toBeInTheDocument()
    expect(screen.getByTestId('form-field-size')).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('form-field-email'), { target: { value: 'a@b.com' } })
    fireEvent.change(screen.getByTestId('form-field-topic'), { target: { value: 'hello' } })
    fireEvent.click(screen.getByTestId('form-submit'))

    await waitFor(() => expect(api.post as any).toHaveBeenCalled())
    expect((api.post as any).mock.calls[0][0]).toBe('/workflows/wf-1/form/submit')
    expect((api.post as any).mock.calls[0][1]).toEqual({
      values: { email: 'a@b.com', topic: 'hello' },
    })
    expect(await screen.findByText(/your run was started/i)).toBeInTheDocument()
  })

  it('shows the API error when a submit is rejected', async () => {
    ;(api.get as any).mockResolvedValue({ data: FORM })
    ;(api.post as any).mockRejectedValue({ response: { data: { detail: 'Too many submissions. Limit is 10 per minute.' } } })
    renderForm()

    expect(await screen.findByText('Intake')).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('form-field-email'), { target: { value: 'a@b.com' } })
    fireEvent.click(screen.getByTestId('form-submit'))
    expect(await screen.findByText(/Too many submissions/)).toBeInTheDocument()
  })

  it('shows the not-found state when the form does not exist', async () => {
    ;(api.get as any).mockRejectedValue({ response: { status: 404, data: { detail: 'Form not found' } } })
    renderForm()
    expect(await screen.findByText(/Form not found/i)).toBeInTheDocument()
  })
})
