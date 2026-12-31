import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { isAbortOrTimeoutError } from '@/utils/apiError'
import { toast } from '@/stores/toastStore'
import type { WF } from '@/pages/WorkflowDetail'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { prependRunToListCache } from '@/api/cachePatch'
import type { WorkflowExecution } from '@/types/api'
import { formatCostUsd } from '../../utils/cost'

interface FormField {
  name: string
  type?: string
  required?: boolean
  options?: string[]
}

interface TestPreflight {
  write_nodes: { node_id: string; node_type: string; name: string; channel?: string | null }[]
  estimate_usd: number
  budget: {
    monthly_limit_usd: number | null
    monthly_spent_usd: number
    monthly_remaining_usd: number | null
    daily_limit_usd: number | null
    daily_spent_usd: number
    daily_remaining_usd: number | null
    hard_limit: boolean
    blocked: boolean
  }
  blocked: boolean
  block_reason: string | null
}

function fmtUsd(n: number | null | undefined): string {
  if (n === null || n === undefined) return 'unlimited'
  return `${formatCostUsd(Number(n))}`
}

/**
 * C7 full version: trigger input (JSON editor, or form fields for a
 * form trigger, or the last payload for a webhook trigger), "Use
 * sample", pre-flight estimate, write-node list with per-run
 * confirmation, Run button, test-run banner. A run started here is a
 * real test execution through the GraphQL execute mutation.
 */
export default function TestDrawer({
  wsId,
  workflow,
  lastInput,
  debug,
  onClose,
  onRunStarted,
  onClearDebug,
  readOnly = false,
  className,
}: {
  wsId: string
  workflow: WF
  /** Guest/viewer: running and saving a sample both write, so the
      drawer body is disabled and the handlers refuse. Close stays. */
  readOnly?: boolean
  /** Extra layout classes from the canvas shell, e.g. a right
      margin clearing the floating inspector (#535). */
  className?: string
  lastInput?: Record<string, unknown> | null
  debug?: { executionId: string; input: Record<string, unknown> } | null
  onClose: () => void
  onRunStarted: (executionId: string) => void
  onClearDebug: () => void
}) {
  const qc = useQueryClient()
  const triggerType = (workflow.trigger_type || 'manual').toLowerCase()
  const sampleInput = (workflow.trigger_config as { sample_input?: Record<string, unknown> } | null)?.sample_input

  // Plain text is a first-class trigger input: a user should be able to
  // type a ticket or message as text and have it wrapped into the
  // trigger payload, instead of hand-writing JSON. The engine unwraps
  // the "input" key back to plain text downstream, so {"input": text}
  // is the payload shape text mode produces. JSON mode is unchanged.
  const TEXT_KEYS = ['input', 'message', 'task', 'prompt']
  const extractText = (payload: Record<string, unknown> | null | undefined): string | null => {
    if (!payload) return null
    if (typeof payload.input === 'string') return payload.input
    for (const key of TEXT_KEYS.slice(1)) {
      if (typeof payload[key] === 'string' && Object.keys(payload).length === 1) {
        return payload[key] as string
      }
    }
    return null
  }

  const initialPayload = (): Record<string, unknown> | null => {
    if (debug) return debug.input ?? {}
    if (sampleInput) return sampleInput
    if (triggerType === 'webhook' && lastInput) return lastInput
    return null
  }

  const initialJson = () => {
    const payload = initialPayload()
    return payload ? JSON.stringify(payload, null, 2) : '{}'
  }

  const [inputJson, setInputJson] = useState(initialJson)
  const [inputMode, setInputMode] = useState<'text' | 'json'>(() => {
    // Text first when the starting payload is empty or already just a
    // plain message; JSON when it carries a richer object.
    const payload = initialPayload()
    if (!payload) return 'text'
    return extractText(payload) !== null ? 'text' : 'json'
  })
  const [inputText, setInputText] = useState(() => extractText(initialPayload()) ?? '')
  const [jsonError, setJsonError] = useState<string | null>(null)
  const [formValues, setFormValues] = useState<Record<string, unknown>>({})
  // One checkbox for the whole write confirmation: checking it means
  // "send deliveries for real, to this test inbox". Default off, so a
  // test run stubs deliveries unless you opt in here.
  const [deliverForReal, setDeliverForReal] = useState(false)
  const [deliverEmailTo, setDeliverEmailTo] = useState('')
  const [lastRunId, setLastRunId] = useState<string | null>(null)

  // Prefill the test inbox with the signed-in user's own email.
  const { data: me } = useQuery({
    queryKey: keys.currentUser,
    queryFn: () => api.get<{ email: string }>('/auth/me').then((r) => r.data),
    staleTime: 10 * 60_000,
    retry: false,
    enabled: !readOnly,
  })
  const emailPrefilled = useRef(false)
  useEffect(() => {
    if (!emailPrefilled.current && me?.email) {
      emailPrefilled.current = true
      setDeliverEmailTo(me.email)
    }
  }, [me])

  const { data: preflight, isError: preflightError } = useQuery({
    queryKey: keys.testPreflight(wsId, workflow.id),
    queryFn: () =>
      api
        .get<TestPreflight>(`/workspaces/${wsId}/workflows/${workflow.id}/test-preflight`)
        .then((r) => r.data),
    enabled: !!wsId && !!workflow.id,
    staleTime: 30_000,
  })

  const { data: formDef } = useQuery({
    queryKey: keys.workflowFormDef(workflow.id),
    queryFn: () =>
      api.get<{ fields: FormField[] }>(`/workflows/${workflow.id}/form`).then((r) => r.data),
    enabled: triggerType === 'form',
    staleTime: 5 * 60_000,
  })

  const formFields: FormField[] = Array.isArray(formDef?.fields) ? formDef.fields : []
  const writeNodes = preflight?.write_nodes ?? []
  const deliverNodes = writeNodes.filter((n) => n.node_type === 'deliver')
  const emailDeliverNodes = deliverNodes.filter((n) => (n.channel || '').toLowerCase() === 'email')
  const blocked = !!preflight?.blocked
  // The single checkbox is the confirmation for any write node: the
  // run only goes ahead for real once you have ticked it.
  const needsConfirmation = writeNodes.length > 0 && !deliverForReal
  const needsEmail = deliverForReal && emailDeliverNodes.length > 0 && !deliverEmailTo.trim()

  const run = useMutation({
    mutationFn: async (inputData: Record<string, unknown>) => {
      // executeWorkflow only creates the PENDING row; the run does not
      // move until it is started, so start it right away. If the start
      // fails the execution stays pending and can be started from the
      // Executions tab instead.
      // Real delivery only ever goes to the email test inbox: a checked
      // box on a Slack/webhook node would fire the real webhook from a
      // test run (the template placeholder target fails the run), so
      // those stay on test-target-or-skip like any other test run.
      // REST twin with a 60s timeout (#453): the GraphQL client aborts
      // at 10s, which on a cold server surfaced as a raw abort and
      // left a possibly-started run unwatched.
      const execution = await api
        .post(`/workspaces/${wsId}/workflows/${workflow.id}/execute`, {
          input_data: inputData,
          is_test: true,
          deliver_for_real: deliverForReal && emailDeliverNodes.length > 0,
          deliver_email_to: deliverEmailTo.trim() || undefined,
        }, { timeout: 60_000 })
        .then((r) => r.data)
      try {
        await api.post(
          `/workspaces/${wsId}/workflows/${workflow.id}/executions/${execution.id}/start`,
          undefined,
          { timeout: 60_000 },
        )
      } catch (err) {
        // The execution row exists and may have started server-side:
        // watch it instead of claiming the run failed.
        return { ...execution, startError: err }
      }
      return execution
    },
    onSuccess: (execution) => {
      // The Executions tab reads this cache (#532): a canvas test
      // run never invalidated it, so it said "No executions yet"
      // until a manual Refresh. Patch the row in and invalidate.
      if (execution?.id) {
        prependRunToListCache<WorkflowExecution>(qc, keys.wfExecutions(workflow.id), {
          ...execution,
          workflow_id: execution.workflow_id ?? workflow.id,
          status: execution.status === 'pending' && !execution.startError ? 'running' : execution.status,
          created_at: execution.created_at ?? new Date().toISOString(),
        })
      }
      qc.invalidateQueries({ queryKey: keys.wfExecutions(workflow.id) })
      invalidateSpend(qc, wsId)
      setLastRunId(execution.id)
      if (execution.startError) {
        toast.error('Test run start unconfirmed', isAbortOrTimeoutError(execution.startError)
          ? 'The start request timed out. The run may still have started, so watch it here before running again.'
          : apiErrorMessage(execution.startError))
      } else {
        toast.success('Test run started', 'Watch the nodes light up on the canvas.')
      }
      onRunStarted(execution.id)
    },
    onError: (err: unknown) => toast.error('Test run failed', isAbortOrTimeoutError(err)
      ? 'The run request timed out before the server answered. It may still have started, so check Executions before running it again.'
      : apiErrorMessage(err)),
  })

  const saveSample = useMutation({
    mutationFn: (sample: Record<string, unknown>) =>
      api
        .patch(`/workspaces/${wsId}/workflows/${workflow.id}`, {
          trigger_config: { ...(workflow.trigger_config || {}), sample_input: sample },
        })
        .then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('Sample saved', 'The current input is now the sample payload.')
    },
    onError: (err: unknown) => toast.error('Could not save sample', apiErrorMessage(err)),
  })

  const parseInput = (): Record<string, unknown> | null => {
    if (triggerType === 'form') return { ...formValues }
    if (inputMode === 'text') {
      return inputText.trim() ? { input: inputText } : {}
    }
    try {
      const parsed = JSON.parse(inputJson || '{}')
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('must be a JSON object')
      }
      return parsed
    } catch (e) {
      setJsonError(e instanceof Error ? e.message : 'Invalid JSON')
      return null
    }
  }

  const switchMode = (mode: 'text' | 'json') => {
    if (mode === inputMode) return
    if (mode === 'text') {
      // Carry the JSON payload across when it is just a plain message;
      // otherwise keep the raw JSON as the text so nothing is lost.
      try {
        const parsed = JSON.parse(inputJson || '{}')
        const text =
          parsed && typeof parsed === 'object' && !Array.isArray(parsed)
            ? extractText(parsed as Record<string, unknown>)
            : null
        setInputText(text ?? inputJson)
      } catch {
        setInputText(inputJson)
      }
      setJsonError(null)
    } else {
      setInputJson(inputText.trim() ? JSON.stringify({ input: inputText }, null, 2) : '{}')
      setJsonError(null)
    }
    setInputMode(mode)
  }

  const startRun = () => {
    if (readOnly) return
    const inputData = parseInput()
    if (inputData === null) return
    setJsonError(null)
    run.mutate(inputData)
  }

  const useSample = () => {
    if (!sampleInput) return
    setInputJson(JSON.stringify(sampleInput, null, 2))
    setInputText(extractText(sampleInput) ?? '')
    setJsonError(null)
  }

  const saveCurrentAsSample = () => {
    if (readOnly) return
    const parsed = parseInput()
    if (parsed === null) return
    saveSample.mutate(parsed)
  }

  const missingRequired = triggerType === 'form' && formFields.some((f) => f.required && (formValues[f.name] === undefined || formValues[f.name] === '' || formValues[f.name] === null))

  return (
    <div
      className={`relative shrink-0 w-72 max-w-full border-l border-surface-600 bg-surface-900 shadow-xl p-4 space-y-4 overflow-y-auto max-lg:absolute max-lg:right-0 max-lg:top-0 max-lg:bottom-0 max-lg:z-40 ${className ?? ''}`}
      data-testid="test-drawer"
    >
      <div className="flex items-center justify-between">
        <h3 className="font-medium">Run / Test</h3>
        <button
          type="button"
          onClick={onClose}
          className="text-surface-400 hover:text-white text-sm"
          aria-label="Close test drawer"
        >
          ✕
        </button>
      </div>

      {/* Disabled fieldset: every input and button in the body goes
          inert for a guest/viewer in one place, close stays live. */}
      <fieldset disabled={readOnly} className="min-w-0 border-0 p-0 m-0 space-y-4">
      {readOnly && (
        <p className="text-xs text-surface-500">Read-only. Sign in with an editing role to run this workflow.</p>
      )}
      {debug && (
        <div className="rounded-lg border border-violet-500/40 bg-violet-500/10 px-3 py-2 text-xs" data-testid="test-drawer-debug-banner">
          <p className="text-violet-300">
            Debugging failed run <span className="font-mono">{debug.executionId.slice(0, 8)}…</span> — the input below is
            pinned from that run. Fix the node, then re-run against the original input.
          </p>
          <button type="button" onClick={onClearDebug} className="text-violet-300 underline mt-1">
            Unpin input
          </button>
        </div>
      )}

      <p className="text-xs text-surface-500">
        This starts a real test run with the input below. It spends real budget and writes a real run record marked as a
        test.
      </p>

      {triggerType === 'form' ? (
        <div className="space-y-3">
          {formFields.length === 0 && (
            <p className="text-xs text-surface-500">This form has no fields — run it with an empty input.</p>
          )}
          {formFields.map((field) => (
            <label key={field.name} className="block">
              <span className="text-xs font-medium text-surface-300">
                {field.name}
                {field.required && <span className="text-red-400"> *</span>}
              </span>
              {field.type === 'textarea' ? (
                <textarea
                  value={String(formValues[field.name] ?? '')}
                  onChange={(e) => setFormValues((v) => ({ ...v, [field.name]: e.target.value }))}
                  rows={3}
                  className="input-field w-full mt-1 text-sm"
                  data-testid={`test-drawer-field-${field.name}`}
                />
              ) : field.type === 'select' ? (
                <select
                  value={String(formValues[field.name] ?? '')}
                  onChange={(e) => setFormValues((v) => ({ ...v, [field.name]: e.target.value }))}
                  className="input-field w-full mt-1 text-sm"
                  data-testid={`test-drawer-field-${field.name}`}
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
                    checked={!!formValues[field.name]}
                    onChange={(e) => setFormValues((v) => ({ ...v, [field.name]: e.target.checked }))}
                    className="h-4 w-4"
                    data-testid={`test-drawer-field-${field.name}`}
                  />
                </span>
              ) : (
                <input
                  type={field.type === 'number' ? 'number' : field.type === 'email' ? 'email' : 'text'}
                  value={String(formValues[field.name] ?? '')}
                  onChange={(e) =>
                    setFormValues((v) => ({
                      ...v,
                      [field.name]: field.type === 'number' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value,
                    }))
                  }
                  className="input-field w-full mt-1 text-sm"
                  data-testid={`test-drawer-field-${field.name}`}
                />
              )}
            </label>
          ))}
        </div>
      ) : (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-surface-300">
              Trigger input{triggerType === 'webhook' ? ' — last received payload' : ''}
            </span>
            <span className="inline-flex rounded-lg border border-surface-700/60 p-0.5" role="group" aria-label="Trigger input format">
              <button
                type="button"
                onClick={() => switchMode('text')}
                aria-pressed={inputMode === 'text'}
                data-testid="test-drawer-input-mode-text"
                className={
                  inputMode === 'text'
                    ? 'px-2.5 py-1 text-xs rounded-md bg-surface-700 text-surface-100'
                    : 'px-2.5 py-1 text-xs rounded-md text-surface-400 hover:text-surface-200'
                }
              >
                Text
              </button>
              <button
                type="button"
                onClick={() => switchMode('json')}
                aria-pressed={inputMode === 'json'}
                data-testid="test-drawer-input-mode-json"
                className={
                  inputMode === 'json'
                    ? 'px-2.5 py-1 text-xs rounded-md bg-surface-700 text-surface-100'
                    : 'px-2.5 py-1 text-xs rounded-md text-surface-400 hover:text-surface-200'
                }
              >
                JSON
              </button>
            </span>
          </div>
          {inputMode === 'text' ? (
            <textarea
              value={inputText}
              onChange={(e) => setInputText(e.target.value)}
              rows={8}
              placeholder={'Type a message, e.g. "Customer asks for a refund on order 123"'}
              className="input-field w-full mt-1 text-sm"
              data-testid="test-drawer-input"
            />
          ) : (
            <textarea
              value={inputJson}
              onChange={(e) => setInputJson(e.target.value)}
              rows={8}
              className="input-field w-full mt-1 text-sm font-mono"
              data-testid="test-drawer-input"
            />
          )}
          {inputMode === 'text' && (
            <p className="text-xs text-surface-500">
              {'Sent as {"input": "your text"} — the workflow reads it as plain text.'}
            </p>
          )}
        </div>
      )}
      {jsonError && <p className="text-xs text-red-400">{jsonError}</p>}

      <div className="flex gap-2">
        {sampleInput && triggerType !== 'form' && (
          <button type="button" onClick={useSample} className="btn-secondary text-xs py-1.5 px-3" data-testid="test-drawer-use-sample">
            Use sample
          </button>
        )}
        {triggerType !== 'form' && (
          <button
            type="button"
            onClick={saveCurrentAsSample}
            disabled={saveSample.isPending}
            className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
            data-testid="test-drawer-save-sample"
          >
            {saveSample.isPending ? 'Saving…' : 'Save as sample'}
          </button>
        )}
      </div>

      {preflightError && (
        <p className="text-xs text-amber-400">
          Could not load the pre-flight estimate; the server still enforces the budget.
        </p>
      )}
      {preflight && (
        <div className="rounded-lg border border-surface-700/50 bg-surface-800/50 px-3 py-2 text-xs space-y-1" data-testid="test-drawer-preflight">
          <p className="text-surface-300">
            Estimated cost: <span className="font-medium text-white">{fmtUsd(preflight.estimate_usd)}</span>
          </p>
          <p className="text-surface-500">
            Daily remaining: {fmtUsd(preflight.budget.daily_remaining_usd)} · Monthly remaining:{' '}
            {fmtUsd(preflight.budget.monthly_remaining_usd)}
          </p>
          {preflight.budget.hard_limit && <p className="text-surface-500">Hard limit is on for this workspace.</p>}
          {blocked && (
            <p className="text-red-400" role="alert">
              {preflight.block_reason}
            </p>
          )}
        </div>
      )}

      {writeNodes.length > 0 && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs space-y-2" data-testid="test-drawer-write-nodes">
          <p className="text-amber-300 font-medium">This run will write outside AgentOS:</p>
          <ul className="list-disc list-inside text-surface-300 space-y-0.5">
            {writeNodes.map((n) => (
              <li key={n.node_id}>
                {n.name} <span className="text-surface-500">({n.node_type})</span>
              </li>
            ))}
          </ul>
          <label className="flex items-start gap-2 text-surface-300 cursor-pointer">
            <input
              type="checkbox"
              checked={deliverForReal}
              onChange={(e) => setDeliverForReal(e.target.checked)}
              className="h-4 w-4 mt-0.5"
              data-testid="test-drawer-deliver-for-real"
            />
            <span>Send deliveries for real, to this test inbox (otherwise deliveries are stubbed).</span>
          </label>
          {emailDeliverNodes.length > 0 && (
            <label className="block">
              <span className="text-surface-300">Test inbox</span>
              <input
                type="email"
                value={deliverEmailTo}
                onChange={(e) => setDeliverEmailTo(e.target.value)}
                placeholder="test inbox — email never goes to a real address without this"
                className="input-field w-full mt-1 text-sm"
                data-testid="test-drawer-deliver-email"
              />
            </label>
          )}
        </div>
      )}

      <button
        type="button"
        onClick={startRun}
        disabled={run.isPending || blocked || needsConfirmation || !!needsEmail || missingRequired}
        className="btn-primary w-full disabled:opacity-40"
        data-testid="test-drawer-run"
        title={
          blocked
            ? preflight?.block_reason || 'Blocked by budget'
            : needsConfirmation
              ? 'Confirm the write nodes first'
              : needsEmail
                ? 'Type the email address for the test delivery'
                : missingRequired
                  ? 'Fill in the required fields'
                  : 'Run this workflow with test input'
        }
      >
        {run.isPending ? 'Starting…' : 'Run'}
      </button>
      {lastRunId && (
        <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 px-3 py-2 text-xs" data-testid="test-drawer-run-banner">
          <p className="text-emerald-300">
            Test run started: <span className="font-mono">{lastRunId.slice(0, 12)}…</span>
          </p>
          <p className="text-surface-500 mt-1">
            Deliveries were stubbed unless you sent them for real in this run. Watch the nodes light up on the canvas.
          </p>
        </div>
      )}
      </fieldset>
    </div>
  )
}

