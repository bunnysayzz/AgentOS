export interface CodeEvaluatorSpec {
  type: 'contains' | 'exact' | 'regex' | 'json_schema' | 'latency' | 'cost'
  value?: string
  schema?: Record<string, unknown>
  max_ms?: number
  max_cost_usd?: number
  case_sensitive?: boolean
}

export interface CodeEvaluatorResult {
  type: string
  passed: boolean
  detail: string
}

export interface TestCase {
  id: string
  input: string
  expected_output?: string | null
  criteria?: string | null
  tags?: string[]
  code_evaluators?: CodeEvaluatorSpec[]
  created_at: string
}

export interface EvalSuite {
  id: string
  agent_id?: string | null
  name: string
  description?: string | null
  test_cases: TestCase[]
  created_at: string
  updated_at: string
}

export interface EvalResult {
  id: string
  test_case_id: string
  input: string
  actual_output: string
  score: number
  judge_reasoning?: string | null
  code_evaluators?: CodeEvaluatorResult[]
  code_summary?: { total: number; passed: number; failed: number; all_passed: boolean } | null
  duration_ms?: number | null
  cost_usd?: number | null
  passed: boolean
  trial_index?: number
  created_at: string
}

export interface EvalPerCase {
  test_case_id: string
  trials: number
  passed_trials: number
  pass_hat_k: number | null
  avg_score: number
}

export interface EvalRun {
  id: string
  suite_id: string
  agent_id?: string | null
  model_name?: string | null
  status: string
  results: EvalResult[]
  summary?: {
    total: number
    passed: number
    failed: number
    pass_rate: number
    avg_score: number
    min_score: number
    max_score: number
    total_cost_usd?: number
    total_tokens?: number
    code_evaluators?: {
      checks_total: number; checks_passed: number
      cases_with_code: number; cases_code_passed: number
    }
    repeat_k?: number
    pass_hat_k?: number | null
    pass_at_1?: number | null
    per_case?: EvalPerCase[]
  } | null
  repeat_k?: number
  created_at: string
  completed_at?: string | null
}

export interface Regression {
  regression_detected: boolean
  current_pass_rate?: number
  previous_pass_rate?: number
  threshold?: number
  message: string
}

export interface EvalAgent {
  id: string
  name: string
}

export const EVAL_STATUS_COLOR: Record<string, string> = {
  pending: 'bg-amber-500/10 text-amber-400',
  running: 'bg-blue-500/10 text-blue-400',
  completed: 'bg-emerald-500/10 text-emerald-400',
  failed: 'bg-red-500/10 text-red-400',
}

export function fmtDate(iso?: string | null) {
  if (!iso) return '-'
  return new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
