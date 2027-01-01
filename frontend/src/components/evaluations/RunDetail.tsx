import { useState } from 'react'
import {
  AlertTriangleIcon, CheckCircleIcon, CheckIcon, PlayIcon,
  PlusIcon, RefreshCwIcon, RocketIcon, XCircleIcon, XIcon,
} from '@/components/Icons'
import { cn } from '@/utils/cn'
import { EVAL_STATUS_COLOR, fmtDate, type EvalRun, type Regression } from '@/components/evaluations/types'
import { formatCostUsd } from '../../utils/cost'

interface RunDetailProps {
  run: EvalRun
  regression: Regression | null
  onExecute: () => void
  executingRun: boolean
  onComplete: () => void
  completing: boolean
  onCheckRegression: () => void
  checkingRegression: boolean
  onRecordResult: (d: { test_case_id: string; input: string; actual_output: string; score: number; judge_reasoning?: string }) => Promise<unknown>
  recording: boolean
}

/** Bottom section: the selected run's summary, regression banner, results. Owns the record-result form. */
export default function RunDetail({
  run, regression,
  onExecute, executingRun, onComplete, completing, onCheckRegression, checkingRegression,
  onRecordResult, recording,
}: RunDetailProps) {
  const [showRecordResult, setShowRecordResult] = useState(false)
  const [resInput, setResInput] = useState('')
  const [resOutput, setResOutput] = useState('')
  const [resScore, setResScore] = useState('0.9')
  const [resReasoning, setResReasoning] = useState('')

  return (
    <div className="glass-panel p-5 space-y-5">
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div>
          <h3 className="font-medium flex items-center gap-2">
            <PlayIcon size={14} className="text-primary-400" />
            Run {run.id.slice(0, 8)}
            <span className={cn('chip text-[10px]', EVAL_STATUS_COLOR[run.status] || 'bg-surface-800 text-surface-400')}>{run.status}</span>
          </h3>
          <p className="text-[11px] text-surface-500 mt-0.5">Created {fmtDate(run.created_at)}{run.agent_id && ` · agent ${run.agent_id.slice(0, 8)}`}</p>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={onExecute}
            disabled={executingRun || run.status === 'completed'}
            className="btn-secondary text-xs py-1.5 px-3 flex items-center gap-1"
            title="Run every test case against the agent or model and LLM-judge the outputs"
          >
            {executingRun ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <RocketIcon size={12} />}
            {executingRun ? 'Running…' : 'Auto-run'}
          </button>
          <button
            onClick={onCheckRegression}
            disabled={checkingRegression || run.status !== 'completed'}
            className="btn-secondary text-xs py-1.5 px-3 flex items-center gap-1"
          >
            {checkingRegression ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <RefreshCwIcon size={12} />}
            Check regression
          </button>
          <button
            onClick={onComplete}
            disabled={completing || run.status === 'completed'}
            className={cn('text-xs py-1.5 px-3 flex items-center gap-1 rounded-xl transition-all', run.status === 'completed' ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20' : 'btn-primary')}
          >
            {completing ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={12} />}
            {run.status === 'completed' ? 'Completed' : 'Complete run'}
          </button>
        </div>
      </div>

      {/* Summary */}
      {run.summary && (
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
            <p className="text-[11px] text-surface-500">Pass rate</p>
            <p className="text-lg font-bold text-emerald-400">{run.summary.pass_rate}%</p>
          </div>
          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
            <p className="text-[11px] text-surface-500">Spend</p>
            <p className="text-lg font-bold text-surface-100">{formatCostUsd((run.summary.total_cost_usd ?? 0))}</p>
            <p className="text-[11px] text-surface-500">{(run.summary.total_tokens ?? 0).toLocaleString()} tokens</p>
          </div>
          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
            <p className="text-[11px] text-surface-500">Avg score</p>
            <p className="text-lg font-bold text-surface-100">{run.summary.avg_score}</p>
          </div>
          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
            <p className="text-[11px] text-surface-500">Passed</p>
            <p className="text-lg font-bold text-surface-100">{run.summary.passed} / {run.summary.total}</p>
          </div>
          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
            <p className="text-[11px] text-surface-500">Score range</p>
            <p className="text-lg font-bold text-surface-100">{run.summary.min_score} – {run.summary.max_score}</p>
          </div>
        </div>
      )}

      {/* Consistency across repeated trials. pass^k is the share of
          cases that passed every trial; pass^1 is the single-trial
          rate. The n label states the real sample size so a small
          suite cannot read as a big measurement. */}
      {run.summary && (run.summary.repeat_k != null || run.summary.pass_hat_k != null || (run.summary.per_case?.length ?? 0) > 0) && (
        <div className="space-y-3" data-testid="eval-consistency">
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
            <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
              <p className="text-[11px] text-surface-500">pass^{run.summary.repeat_k ?? 1} (passed every trial)</p>
              <p className="text-lg font-bold text-surface-100">
                {run.summary.pass_hat_k != null ? `${Math.round(run.summary.pass_hat_k * 100)}%` : '-'}
              </p>
            </div>
            <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
              <p className="text-[11px] text-surface-500">pass^1 (single trial)</p>
              <p className="text-lg font-bold text-surface-100">
                {run.summary.pass_at_1 != null ? `${Math.round(run.summary.pass_at_1 * 100)}%` : '-'}
              </p>
            </div>
            <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30 col-span-2 sm:col-span-1">
              <p className="text-[11px] text-surface-500">Sample size</p>
              <p className="text-sm font-medium text-surface-100 mt-1">
                {`n = ${run.summary.per_case?.length ?? run.summary.total} ${(run.summary.per_case?.length ?? run.summary.total) === 1 ? 'case' : 'cases'} x k = ${run.summary.repeat_k ?? 1} ${(run.summary.repeat_k ?? 1) === 1 ? 'trial' : 'trials'}`}
                {(run.summary.per_case?.length ?? 0) > 0 && (
                  <> ({run.summary.per_case!.reduce((sum, c) => sum + c.trials, 0)} trials total)</>
                )}
              </p>
            </div>
          </div>
          {(run.summary.per_case?.length ?? 0) > 0 && (
            <div className="space-y-2">
              <p className="text-xs font-medium text-surface-400 uppercase tracking-wide">Per-case consistency</p>
              {run.summary.per_case!.map((c) => (
                <div key={c.test_case_id} className="flex items-center justify-between gap-3 flex-wrap py-2 px-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
                  <span className="text-xs font-mono text-surface-400">{c.test_case_id.slice(0, 8)}</span>
                  <span className="text-xs text-surface-300">
                    {c.passed_trials}/{c.trials} trials passed
                    {c.pass_hat_k != null && <> · pass^k {Math.round(c.pass_hat_k * 100)}%</>}
                    {' · avg score '}{c.avg_score}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Regression banner */}
      {regression && (
        <div className={cn(
          'flex items-start gap-2 p-3 rounded-xl border',
          regression.regression_detected
            ? 'bg-red-500/10 border-red-500/20 text-red-300'
            : 'bg-emerald-500/10 border-emerald-500/20 text-emerald-300',
        )}>
          {regression.regression_detected ? <AlertTriangleIcon size={16} className="flex-shrink-0 mt-0.5" /> : <CheckCircleIcon size={16} className="flex-shrink-0 mt-0.5" />}
          <div>
            <p className="text-sm font-medium">{regression.message}</p>
            {regression.previous_pass_rate != null && (
              <p className="text-xs mt-0.5 opacity-80">
                Previous run pass rate: {regression.previous_pass_rate}% · current: {regression.current_pass_rate}% · threshold {regression.threshold}%
              </p>
            )}
          </div>
        </div>
      )}

      {/* Results */}
      <div>
        <div className="flex items-center justify-between mb-2">
          <p className="text-xs font-medium text-surface-400 uppercase tracking-wide">Results ({run.results?.length || 0})</p>
          <button
            onClick={() => setShowRecordResult(!showRecordResult)}
            className={cn('text-xs px-3 py-1.5 rounded-xl flex items-center gap-1 transition-all', showRecordResult ? 'bg-surface-800 text-surface-300' : 'btn-secondary')}
          >
            {showRecordResult ? <XIcon size={12} /> : <PlusIcon size={12} />}
            {showRecordResult ? 'Close' : 'Record result'}
          </button>
        </div>

        {showRecordResult && (
          <div className="space-y-2 mb-4 p-4 rounded-xl bg-surface-800/40 border border-surface-700/30">
            <textarea
              value={resInput}
              onChange={(e) => setResInput(e.target.value)}
              placeholder="Input"
              className="input-field font-mono text-sm min-h-[50px] resize-y"
              rows={2}
            />
            <textarea
              value={resOutput}
              onChange={(e) => setResOutput(e.target.value)}
              placeholder="Actual output"
              className="input-field font-mono text-sm min-h-[50px] resize-y"
              rows={2}
            />
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
              <input
                type="number"
                min={0}
                max={1}
                step={0.05}
                value={resScore}
                onChange={(e) => setResScore(e.target.value)}
                placeholder="Score 0.0 – 1.0"
                className="input-field text-sm"
              />
              <input
                value={resReasoning}
                onChange={(e) => setResReasoning(e.target.value)}
                placeholder="Judge reasoning (optional)"
                className="input-field text-sm"
              />
            </div>
            <button
              onClick={() => {
                onRecordResult({
                  test_case_id: 'manual',
                  input: resInput,
                  actual_output: resOutput,
                  score: Number(resScore) || 0,
                  judge_reasoning: resReasoning || undefined,
                }).then(
                  () => { setResInput(''); setResOutput(''); setResReasoning(''); setShowRecordResult(false) },
                  () => {},
                )
              }}
              disabled={!resInput.trim() || !resOutput.trim() || recording}
              className="btn-primary text-xs py-1.5 px-3 flex items-center gap-1"
            >
              {recording ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={12} />}
              Record
            </button>
          </div>
        )}

        <div className="space-y-2 max-h-[320px] overflow-y-auto">
          {(run.results || []).length === 0 ? (
            <p className="text-xs text-surface-600 py-4 text-center">No results recorded for this run</p>
          ) : (
            run.results.map((res) => (
              <div key={res.id} className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/30">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    {res.passed ? (
                      <CheckCircleIcon size={14} className="text-emerald-400" />
                    ) : (
                      <XCircleIcon size={14} className="text-red-400" />
                    )}
                    <span className="text-xs font-mono text-surface-400">{res.test_case_id.slice(0, 8)}</span>
                    {res.trial_index != null && (
                      <span className="chip text-[10px]">trial #{res.trial_index}</span>
                    )}
                  </div>
                  <span className="flex items-center gap-1.5">
                    <span className={cn('chip text-[10px]', res.score >= 0.7 ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400')}>
                      judge {Math.round(res.score * 100)}%
                    </span>
                    {res.code_summary && (
                      <span className={cn('chip text-[10px]', res.code_summary.all_passed ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400')}>
                        code {res.code_summary.passed}/{res.code_summary.total}
                      </span>
                    )}
                  </span>
                </div>
                <p className="text-xs text-surface-400 mt-1.5 line-clamp-2">{res.input}</p>
                <p className="text-xs text-surface-300 mt-1 line-clamp-2"><span className="text-surface-500">Output:</span> {res.actual_output}</p>
                {res.judge_reasoning && <p className="text-[11px] text-surface-500 mt-1 italic line-clamp-2">{res.judge_reasoning}</p>}
                {(res.code_evaluators || []).length > 0 && (
                  <ul className="mt-1.5 space-y-0.5">
                    {(res.code_evaluators || []).map((check, i) => (
                      <li key={i} className={cn('text-[11px]', check.passed ? 'text-emerald-400' : 'text-red-400')}>
                        {check.passed ? 'Pass' : 'Fail'}: code {check.type} - {check.detail}
                      </li>
                    ))}
                  </ul>
                )}
                {(res.duration_ms != null || res.cost_usd != null) && (
                  <p className="text-[11px] text-surface-500 mt-1">
                    {res.duration_ms != null ? `${Math.round(res.duration_ms)}ms` : ''}
                    {res.duration_ms != null && res.cost_usd != null ? ' · ' : ''}
                    {res.cost_usd != null ? formatCostUsd(res.cost_usd) : ''}
                  </p>
                )}
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  )
}
