/**
 * Shared API response types + a single error-message extractor.
 *
 * Before P2, every page typed API failures as `err: any` and reached into
 * `err?.response?.data?.detail` inline. This module is the one place that
 * knows the Axios error shape, so pages write `onError: (err: unknown) =>
 * toast.error('…', apiErrorMessage(err))` and never touch `any`.
 */

import { formatValidationDetail, isSafeDisplayMessage } from '@/utils/apiError'

export interface ApiErrorBody {
  detail?: string | { loc?: unknown; msg?: unknown }[]
  message?: string
}

/** Minimal shape of an Axios-style failure (response / code / message). */
export interface ApiError {
  response?: { data?: ApiErrorBody | string; status?: number }
  code?: string
  message?: string
}

/** True for values shaped like an Axios error (incl. Firebase-style `{ code, message }`). */
export function isApiError(err: unknown): err is ApiError {
  return typeof err === 'object' && err !== null && ('response' in err || 'code' in err || 'message' in err)
}

/** Best human-readable message from any thrown value. Never returns ''.
 * Precedence matches the old call sites (`apiErrorDetail(err) ||
 * errorMessage(err) || fallback`): server detail first, then the Error
 * message, then the fallback. An AxiosError's generic message ('Create
 * failed') must never shadow the server's detail. Never returns a raw
 * GraphQL client error: graphql-request builds its message as
 * "GraphQL Error (Code: 500): {\"response\": ..., \"request\":
 * {\"query\": \"...\", \"variables\": {...}}}", and showing that in a toast
 * is the raw dump the dashboard showed on Dec 9. Such messages fall
 * through to the fallback instead. */
export function apiErrorMessage(err: unknown, fallback = 'Something went wrong'): string {
  if (typeof err === 'string' && err) return isSafeDisplayMessage(err) ? err : fallback
  if (isApiError(err)) {
    const data = err.response?.data
    if (typeof data === 'string' && data) return isSafeDisplayMessage(data) ? data : fallback
    if (data && typeof data === 'object') {
      if (typeof data.detail === 'string' && data.detail) return isSafeDisplayMessage(data.detail) ? data.detail : fallback
      const validation = formatValidationDetail(data.detail)
      if (validation) return validation
      if (typeof data.message === 'string' && data.message) return isSafeDisplayMessage(data.message) ? data.message : fallback
    }
    // A GraphQL errors array carries the server's own short message;
    // prefer it over err.message, which embeds the query + variables.
    const gqlErrors = (err.response as { errors?: { message?: unknown }[] } | undefined)?.errors
    if (Array.isArray(gqlErrors)) {
      const first = gqlErrors.find(
        (e) => typeof e === 'object' && e !== null && typeof e.message === 'string',
      )
      if (first?.message && isSafeDisplayMessage(first.message as string)) {
        return first.message as string
      }
    }
    if (err.message && isSafeDisplayMessage(err.message)) return err.message
  }
  if (err instanceof Error && err.message && isSafeDisplayMessage(err.message)) return err.message
  return fallback
}

/**
 * Like apiErrorMessage, but returns undefined when there is no detail -
 * for `toast.error(title, apiErrorDetail(err))`, preserving the old
 * behaviour of showing no message instead of a generic one. A 422
 * validation list is formatted field by field (#439); the Error's
 * own message is not the server's detail.
 */
export function apiErrorDetail(err: unknown): string | undefined {
  if (typeof err === 'string') return isSafeDisplayMessage(err) ? err || undefined : undefined
  if (isApiError(err)) {
    const data = err.response?.data
    if (typeof data === 'string') return isSafeDisplayMessage(data) ? data || undefined : undefined
    if (data && typeof data === 'object' && typeof data.detail === 'string') return isSafeDisplayMessage(data.detail) ? data.detail || undefined : undefined
    if (data && typeof data === 'object') return formatValidationDetail(data.detail)
    return undefined
  }
  return undefined
}

/** Firebase-style error: `{ code: 'auth/too-many-requests', message }`. */
export function errorCode(err: unknown): string {
  if (typeof err === 'object' && err !== null && 'code' in err && typeof (err as { code: unknown }).code === 'string') {
    return (err as { code: string }).code
  }
  return ''
}

/** The `.message` of an Error, or '' - for message-only checks. */
export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : ''
}

// ─── Execution / graph shapes (backend: schemas/workflow.py, execution_graph.py) ──

export interface ExecNode {
  id: string
  node_name?: string | null
  node_type: string
  status: string
  duration_ms?: number | null
  cost_usd?: number | null
  prompt_tokens?: number | null
  completion_tokens?: number | null
  error_message?: string | null
  created_at: string
}

export interface ExecutionGraph {
  nodes: ExecNode[]
  total_duration_ms: number
  total_cost_usd: number
  total_tokens: number
}

export interface ExecutionTrace {
  execution_id: string
  kind: string
  workspace_id?: string | null
  graph: ExecutionGraph
  runs: Array<{ run_id: string; agent_name?: string | null; status: string; usage: { total_tokens: number; cost_usd: number }; child_runs?: Array<{ run_id: string; agent_name?: string | null; usage: { total_tokens: number; cost_usd: number } }> }>
  steps: Array<{ kind: string; name?: string | null; status: string; tool_name?: string | null; tool_version?: number | null; run_id?: string }>
  llm_calls: Array<{ id: string; model_name: string; total_tokens: number; cost_usd: number; cost_known?: boolean; cost_source?: string; is_error?: boolean }>
  telemetry_events: Array<{ id: string; event_name: string; cost_usd?: number | null }>
  totals: {
    tokens: number
    cost_usd: number
    ledger_tokens: number
    ledger_cost_usd: number
    graph_tokens: number
    graph_cost_usd: number
    run_tokens: number
    run_cost_usd: number
    totals_agree: boolean
    excluded_error_tokens?: number
    excluded_error_calls?: number
  }
}

export interface AgentExecution {
  id: string
  status: string
  total_tokens?: number | null
  cost_usd?: number | null
  output_data?: { response?: string } | null
  error_message?: string | null
  created_at?: string
}

export interface WorkflowExecutionChildRun {
  run_id: string
  agent_id?: string | null
  agent_name?: string | null
  status?: string | null
  total_tokens?: number
  cost_usd?: number
  created_at?: string | null
}

export interface WorkflowExecution {
  id: string
  workflow_id: string
  status: string
  triggered_by?: string | null
  trigger_source?: string | null
  is_test?: boolean
  trigger_event?: Record<string, unknown> | null
  input_data?: Record<string, unknown> | null
  output_data?: Record<string, unknown> | null
  error_message?: string | null
  started_at?: string | null
  completed_at?: string | null
  duration_ms?: number | null
  workflow_version?: number | null
  total_tokens?: number | null
  total_cost_usd?: number | null
  created_at: string
  child_runs?: WorkflowExecutionChildRun[]
}

// ─── Agent config (free-form dict the backend persists; detail + create agree) ──

export interface BudgetEnvelope {
  enabled: boolean
  downgrade_at_pct?: number | null
  fallback_model?: string | null
  fallback_provider?: string | null
  partial_at_cap?: boolean
}

export interface AgentGuardrails {
  output_schema?: Record<string, unknown> | null
  output_max_retries?: number
  approval_mode?: string
  [key: string]: unknown
}

export interface AgentConfig {
  memory_mode?: string
  memory_enabled?: boolean
  knowledge_enabled?: boolean
  guardrails?: AgentGuardrails
  injected_secrets?: string[]
  budget_envelope?: BudgetEnvelope
  [key: string]: unknown
}

// ─── Misc list shapes ──

export interface SecretSummary {
  id: string
  name: string
  slug?: string
  environment?: string
}

export interface PromptVersion {
  version?: number
  content?: string
  commit_message?: string | null
}

export interface ModelInfo {
  model_name: string
}

export interface ModelListResponse {
  models: ModelInfo[]
}
