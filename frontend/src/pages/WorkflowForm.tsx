import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { useMutation, useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'

interface FormField {
  name: string
  type: string
  required: boolean
  options?: string[]
}

interface FormDefinition {
  workflow_id: string
  workflow_name: string
  fields: FormField[]
}

/**
 * Public workflow form page at /workflows/:id/form. No login needed:
 * anyone with the link can submit it. The page never shows workflow
 * internals - only the workflow name and the form fields.
 */
export default function WorkflowForm() {
  const { id } = useParams<{ id?: string }>()
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [submitted, setSubmitted] = useState(false)

  const { data, isLoading, isError } = useQuery({
    queryKey: keys.workflowForm(id),
    queryFn: () => api.get<FormDefinition>(`/workflows/${id}/form`).then((r) => r.data),
    enabled: !!id,
    retry: false,
  })

  const submit = useMutation({
    mutationFn: (vals: Record<string, unknown>) =>
      api.post(`/workflows/${id}/form/submit`, { values: vals }).then((r) => r.data),
    onSuccess: () => setSubmitted(true),
  })

  const setField = (name: string, value: unknown) =>
    setValues((prev) => ({ ...prev, [name]: value }))

  if (isLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950">
        <p className="text-surface-500 text-sm">Loading form…</p>
      </div>
    )
  }

  if (isError || !data) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950 px-4">
        <div className="text-center space-y-2 max-w-md">
          <p className="text-sm font-mono uppercase tracking-[0.3em] text-primary-400">Form not found</p>
          <p className="text-surface-400 text-sm">
            This form doesn&apos;t exist, or the workflow isn&apos;t published yet. Check the link and try again.
          </p>
        </div>
      </div>
    )
  }

  if (submitted) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface-950 px-4">
        <div className="text-center space-y-2 max-w-md">
          <p className="text-lg font-semibold">Thanks — your run was started.</p>
          <p className="text-surface-400 text-sm">
            {data.workflow_name} received your submission and is running it now.
          </p>
        </div>
      </div>
    )
  }

  const fields = Array.isArray(data.fields) ? data.fields : []

  return (
    <div className="min-h-screen flex items-start justify-center bg-surface-950 px-4 py-12">
      <div className="w-full max-w-lg space-y-6">
        <div>
          <p className="text-[11px] font-mono uppercase tracking-[0.3em] text-primary-400">AgentOS</p>
          <h1 className="text-[32px] font-extrabold mt-1">{data.workflow_name}</h1>
        </div>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault()
            submit.mutate(values)
          }}
        >
          {fields.length === 0 && (
            <p className="text-sm text-surface-500">This form has no fields — submit to run the workflow.</p>
          )}
          {fields.map((field) => (
            <label key={field.name} className="block">
              <span className="text-xs font-medium text-surface-300">
                {field.name}
                {field.required && <span className="text-red-400"> *</span>}
              </span>
              {field.type === 'textarea' ? (
                <textarea
                  value={String(values[field.name] ?? '')}
                  onChange={(e) => setField(field.name, e.target.value)}
                  required={field.required}
                  rows={4}
                  className="input-field w-full mt-1 py-1.5 text-sm"
                  data-testid={`form-field-${field.name}`}
                />
              ) : field.type === 'select' ? (
                <select
                  value={String(values[field.name] ?? '')}
                  onChange={(e) => setField(field.name, e.target.value)}
                  required={field.required}
                  className="input-field w-full mt-1 py-1.5 text-sm"
                  data-testid={`form-field-${field.name}`}
                >
                  <option value="">Select…</option>
                  {(field.options || []).map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </select>
              ) : field.type === 'checkbox' ? (
                <span className="flex items-center gap-2 mt-1">
                  <input
                    type="checkbox"
                    checked={!!values[field.name]}
                    onChange={(e) => setField(field.name, e.target.checked)}
                    className="h-4 w-4"
                    data-testid={`form-field-${field.name}`}
                  />
                </span>
              ) : (
                <input
                  type={field.type === 'number' ? 'number' : field.type === 'email' ? 'email' : 'text'}
                  value={String(values[field.name] ?? '')}
                  onChange={(e) =>
                    setField(field.name, field.type === 'number' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value)
                  }
                  required={field.required}
                  className="input-field w-full mt-1 py-1.5 text-sm"
                  data-testid={`form-field-${field.name}`}
                />
              )}
            </label>
          ))}
          {submit.isError && (
            <p className="text-xs text-red-400" role="alert">
              {apiErrorMessage(submit.error, 'Could not submit the form.')}
            </p>
          )}
          <button
            type="submit"
            disabled={submit.isPending}
            className="btn-primary w-full"
            data-testid="form-submit"
          >
            {submit.isPending ? 'Submitting…' : 'Submit'}
          </button>
        </form>
      </div>
    </div>
  )
}
