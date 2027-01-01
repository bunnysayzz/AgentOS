import { plural } from '@/utils/plural'
import { useEffect, useState } from 'react'
import { EyeIcon, PlayIcon, PlusIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'
import { EVAL_STATUS_COLOR, type CodeEvaluatorSpec, type EvalAgent, type EvalRun, type EvalSuite } from '@/components/evaluations/types'

interface SuiteDetailProps {
  suite: EvalSuite | null
  agents: EvalAgent[]
  runs: EvalRun[]
  selectedRunId: string | null
  onSelectRun: (id: string | null) => void
  onAddTestCase: (d: { input: string; expected_output?: string; criteria?: string; code_evaluators?: CodeEvaluatorSpec[] }) => Promise<unknown>
  addingTc: boolean
  onCreateRun: (d: { suite_id: string; agent_id?: string; model_name?: string; repeat_k?: number }) => Promise<unknown>
  creatingRun: boolean
}

/** Right column: the selected suite's test cases + runs. Owns both mini-forms. */
export default function SuiteDetail({
  suite, agents, runs, selectedRunId, onSelectRun,
  onAddTestCase, addingTc, onCreateRun, creatingRun,
}: SuiteDetailProps) {
  // New test case form
  const [tcInput, setTcInput] = useState('')
  const [tcExpected, setTcExpected] = useState('')
  const [tcCriteria, setTcCriteria] = useState('')
  // Batch 16 (#539): one deterministic code check per new case.
  // No LLM spend; the result shows next to the judge score.
  const [codeType, setCodeType] = useState('')
  const [codeValue, setCodeValue] = useState('')
  const buildCodeEvaluators = (): CodeEvaluatorSpec[] | undefined => {
    if (!codeType) return undefined
    if (codeType === 'latency') return [{ type: 'latency', max_ms: Number(codeValue) }]
    if (codeType === 'cost') return [{ type: 'cost', max_cost_usd: Number(codeValue) }]
    if (codeType === 'json_schema') {
      try { return [{ type: 'json_schema', schema: JSON.parse(codeValue) }] } catch { return undefined }
    }
    return [{ type: codeType as CodeEvaluatorSpec['type'], value: codeValue }]
  }
  // New run form
  const [runAgentId, setRunAgentId] = useState('')
  const [runModel, setRunModel] = useState('')
  const [repeatK, setRepeatK] = useState(1)
  // A suite linked to an agent preselects it: one click runs the
  // suite against the agent it was written for.
  const linkedAgent = agents.find((a) => a.id === suite?.agent_id)
  const caseCount = suite?.test_cases?.length ?? 0
  // Only a case-less suite cannot run. An unpicked agent is fine:
  // the run falls back to the suite/default agent server-side, so
  // that is a hint, not a block.
  const runBlockedReason = suite && caseCount === 0
    ? 'Add at least one test case above before running this suite.'
    : null
  const runHint = suite && caseCount > 0 && !runAgentId && !linkedAgent
    ? 'No agent picked: the run uses the default agent. Pick one below to run against a specific agent.'
    : null
  useEffect(() => {
    setRunAgentId(suite?.agent_id ?? '')
  }, [suite?.id, suite?.agent_id])

  return (
    <div className="glass-panel p-5">
      {!suite ? (
        <div className="py-12 text-center" data-testid="eval-empty-guidance">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-surface-800 border border-surface-700/50 flex items-center justify-center"><EyeIcon size={28} className="text-surface-500" /></div>
          <p className="text-surface-300 text-sm font-medium">No suite selected</p>
          <ol className="mt-3 space-y-1.5 text-sm text-surface-400 list-decimal list-inside text-left max-w-md mx-auto">
            <li>Create a suite on the left, named for what it measures.</li>
            <li>Add test cases: an input, and the expected output or criteria.</li>
            <li>Run the suite against an agent before and after a prompt or model change, and compare pass rate.</li>
            <li>Shortcut: open a finished run on an agent page and use Make test from run to turn a real failure into a case.</li>
          </ol>
        </div>
      ) : (
        <div className="space-y-5">
          <div>
            <h3 className="font-medium">{suite.name}</h3>
            {suite.description && <p className="text-xs text-surface-500 mt-0.5">{suite.description}</p>}
            {linkedAgent && (
              <span className="chip text-[11px] mt-2" data-testid="eval-linked-agent">
                Linked agent: {linkedAgent.name}
              </span>
            )}
          </div>

          {/* Test cases */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <p className="text-xs font-medium text-surface-400 uppercase tracking-wide">Test cases ({suite.test_cases?.length || 0})</p>
            </div>
            {(suite.test_cases || []).length === 0 && (
              <p className="text-xs text-surface-500 py-2" data-testid="eval-no-cases-guidance">
                No test cases yet. Add the first one below: paste a real input your agent gets,
                plus what a good answer looks like. Five honest cases beat fifty invented ones.
              </p>
            )}
            <div className="space-y-2 max-h-[200px] overflow-y-auto">
              {(suite.test_cases || []).map((tc) => (
                <div key={tc.id} className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
                  <p className="text-sm text-surface-200">{tc.input}</p>
                  {tc.expected_output && <p className="text-xs text-surface-500 mt-1"><span className="text-surface-400">Expected:</span> {tc.expected_output}</p>}
                  {(tc.code_evaluators || []).length > 0 && (
                    <div className="flex gap-1.5 mt-1.5 flex-wrap">
                      {(tc.code_evaluators || []).map((check, i) => (
                        <span key={i} className="chip text-[10px]">
                          code: {check.type}
                          {check.value ? ` ${check.value}` : ''}
                          {check.max_ms ? ` under ${check.max_ms}ms` : ''}
                          {check.max_cost_usd != null ? ` under $${check.max_cost_usd}` : ''}
                        </span>
                      ))}
                    </div>
                  )}
                  {(tc.tags || []).length > 0 && (
                    <div className="flex gap-1.5 mt-1.5 flex-wrap">
                      {tc.tags!.map((t) => (
                        <span key={t} className="chip text-[10px]">{t}</span>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </div>

            {/* Add test case */}
            <div className="mt-3 space-y-2">
              <textarea
                value={tcInput}
                onChange={(e) => setTcInput(e.target.value)}
                placeholder="Test case input…"
                className="input-field font-mono text-sm min-h-[60px] resize-y"
                rows={2}
              />
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                <input
                  value={tcExpected}
                  onChange={(e) => setTcExpected(e.target.value)}
                  placeholder="Expected output (optional)"
                  className="input-field text-sm"
                />
                <input
                  value={tcCriteria}
                  onChange={(e) => setTcCriteria(e.target.value)}
                  placeholder="Criteria (optional)"
                  className="input-field text-sm"
                />
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                <select
                  value={codeType}
                  onChange={(e) => setCodeType(e.target.value)}
                  className="select-field text-sm"
                  aria-label="Code evaluator type"
                >
                  <option value="">No code check (judge only)</option>
                  <option value="contains">Code: output contains</option>
                  <option value="exact">Code: output equals exactly</option>
                  <option value="regex">Code: output matches regex</option>
                  <option value="json_schema">Code: output fits JSON schema</option>
                  <option value="latency">Code: latency ceiling (ms)</option>
                  <option value="cost">Code: cost ceiling (USD)</option>
                </select>
                {codeType && (
                  <input
                    value={codeValue}
                    onChange={(e) => setCodeValue(e.target.value)}
                    placeholder={
                      codeType === 'latency' ? 'Max milliseconds, e.g. 5000'
                      : codeType === 'cost' ? 'Max cost USD, e.g. 0.05'
                      : codeType === 'json_schema' ? 'JSON schema, e.g. {"type":"object","required":["status"]}'
                      : codeType === 'exact' ? 'Exact value (blank uses expected output)'
                      : 'Value to check'
                    }
                    className="input-field text-sm"
                    aria-label="Code evaluator value"
                  />
                )}
              </div>
              {codeType && (
                <p className="text-[11px] text-surface-500">
                  Code checks are deterministic and free: no judge spend. A failed
                  code check fails the case next to the judge score.
                </p>
              )}
              <button
                onClick={() => {
                  // Clear only on success - a failed save keeps the typed input.
                  onAddTestCase({ input: tcInput, expected_output: tcExpected || undefined, criteria: tcCriteria || undefined, code_evaluators: buildCodeEvaluators() }).then(
                    () => { setTcInput(''); setTcExpected(''); setTcCriteria(''); setCodeType(''); setCodeValue('') },
                    () => {},
                  )
                }}
                disabled={!tcInput.trim() || addingTc}
                className="btn-secondary text-xs py-1.5 px-3 flex items-center gap-1"
              >
                {addingTc ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <PlusIcon size={12} />}
                Add test case
              </button>
            </div>
          </div>

          {/* Runs */}
          <div>
            <div className="flex items-center justify-between mb-2">
              <p className="text-xs font-medium text-surface-400 uppercase tracking-wide">Runs ({runs.length})</p>
              <button
                onClick={() => {
                  onCreateRun({ suite_id: suite.id, agent_id: runAgentId || undefined, model_name: runModel || undefined, repeat_k: repeatK }).then(
                    () => { setRunAgentId(''); setRunModel('') },
                    () => {},
                  )
                }}
                disabled={creatingRun || !!runBlockedReason}
                title={runBlockedReason || undefined}
                className="btn-secondary text-xs py-1.5 px-3 flex items-center gap-1"
              >
                {creatingRun ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <PlayIcon size={12} />}
                New Run
              </button>
            </div>

            {runBlockedReason && (
              <p className="text-xs text-amber-300 mb-2" data-testid="eval-new-run-reason">{runBlockedReason}</p>
            )}
            {runHint && (
              <p className="text-xs text-surface-500 mb-2" data-testid="eval-new-run-hint">{runHint}</p>
            )}
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 mb-3">
              <select
                value={runAgentId}
                onChange={(e) => setRunAgentId(e.target.value)}
                className="select-field text-sm w-full min-w-0 sm:col-span-2"
                aria-label="Agent for new run"
                title={agents.find((a) => a.id === runAgentId)?.name || 'No agent (use default)'}
              >
                <option value="">No agent (use default)</option>
                {agents.map((a) => (
                  <option key={a.id} value={a.id} title={a.name}>
                    {a.id === suite.agent_id ? `${a.name} (linked)` : a.name}
                  </option>
                ))}
              </select>
              <input
                value={runModel}
                onChange={(e) => setRunModel(e.target.value)}
                placeholder="Model (optional, e.g. gpt-4o)"
                className="input-field text-sm"
              />
              <label className="block">
                <span className="text-xs text-surface-400">Repeat each case (k)</span>
                <select
                  value={repeatK}
                  onChange={(e) => setRepeatK(Number(e.target.value))}
                  className="select-field text-sm mt-1"
                  data-testid="eval-repeat-k"
                >
                  {[1, 3, 5, 8].map((k) => (
                    <option key={k} value={k}>{k === 1 ? '1 trial (single pass)' : `${k} trials per case`}</option>
                  ))}
                </select>
              </label>
              <p className="text-[11px] text-surface-500 self-end pb-1 sm:col-span-2">
                Repeating shows consistency (pass^k), not just one lucky pass. Cost grows with k.
              </p>
            </div>

            <div className="space-y-2 max-h-[200px] overflow-y-auto">
              {runs.length === 0 ? (
                <p className="text-xs text-surface-500 py-4 text-center" data-testid="eval-no-runs-guidance">
                  No runs yet. Pick an agent above and click New Run; results score each case
                  so a prompt change cannot silently make answers worse.
                </p>
              ) : (
                runs.map((run) => (
                  <div
                    key={run.id}
                    onClick={() => onSelectRun(run.id)}
                    className={cn(
                      'p-3 rounded-xl cursor-pointer transition-all border',
                      selectedRunId === run.id
                        ? 'bg-primary-500/10 border-primary-500/30'
                        : 'bg-surface-800/50 border-transparent hover:bg-surface-800',
                    )}
                  >
                    <div className="flex items-center justify-between">
                      <span className={cn('chip text-[10px]', EVAL_STATUS_COLOR[run.status] || 'bg-surface-800 text-surface-400')}>{run.status}</span>
                      <span className="text-[11px] text-surface-600 font-mono">{run.id.slice(0, 8)}</span>
                    </div>
                    <div className="flex items-center gap-3 mt-1.5 text-[11px] text-surface-500">
                      {run.summary && <span>Pass rate: <span className="text-surface-300">{run.summary.pass_rate}%</span></span>}
                      {run.summary && <span>Avg score: <span className="text-surface-300">{run.summary.avg_score}</span></span>}
                      {(run.summary?.repeat_k ?? run.repeat_k ?? 1) > 1 && (
                        <span>k={run.summary?.repeat_k ?? run.repeat_k}{run.summary?.pass_hat_k != null ? ` · pass^k ${Math.round(run.summary.pass_hat_k * 100)}%` : ''}</span>
                      )}
                      <span>{plural(run.results?.length || 0, 'result')}</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
