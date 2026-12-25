import type { PublicRun } from '@/components/RunList'
import { CheckCircleIcon, ReceiptIcon, XCircleIcon } from '@/components/Icons'
import { formatCostUsd } from '../utils/cost'

function durationText(ms: number | null | undefined): string {
  if (ms == null) return 'not recorded'
  if (ms < 1000) return `${Math.round(ms)}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

function valueText(value: number | null | undefined, format?: (n: number) => string): string {
  if (value == null) return 'not recorded'
  return format ? format(value) : String(value)
}

/** Answer receipts for a finished run: the tools, citations, model,
 * tokens, cost and duration that actually produced the answer, read
 * from the stored trace. Missing data says not recorded, never a
 * guessed number. Tool rows anchor to their trace step seq. */
export default function RunReceipts({ run }: { run: PublicRun }) {
  const receipts = run.receipts
  if (!receipts) return null
  const tools = receipts.tools_used ?? []
  const citations = receipts.citations
  const validation = receipts.output_validation ?? run.output_validation
  return (
    <div
      className="rounded-xl border border-surface-700/30 bg-surface-900/40 p-3 space-y-2"
      data-testid="run-receipts"
    >
      <p className="microlabel flex items-center gap-1.5">
        <ReceiptIcon size={13} /> Answer receipts
      </p>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
        <div>
          <dt className="text-surface-500">Model</dt>
          <dd className="text-surface-200 font-mono break-all">
            {receipts.model || 'not recorded'}
            {receipts.provider ? ` (${receipts.provider})` : ''}
          </dd>
        </div>
        <div>
          <dt className="text-surface-500">Duration</dt>
          <dd className="text-surface-200">{durationText(receipts.duration_ms)}</dd>
        </div>
        <div>
          <dt className="text-surface-500">Tokens</dt>
          <dd className="text-surface-200">
            {valueText(receipts.total_tokens)}
            {receipts.prompt_tokens != null || receipts.completion_tokens != null
              ? ` (${receipts.prompt_tokens ?? 'not recorded'} in, ${receipts.completion_tokens ?? 'not recorded'} out)`
              : ''}
          </dd>
        </div>
        <div>
          <dt className="text-surface-500">Cost</dt>
          <dd className="text-surface-200">
            {valueText(receipts.cost_usd, (n) => `${formatCostUsd(Number(n))}`)}
          </dd>
        </div>
      </dl>

      <div className="text-xs">
        <p className="text-surface-500 mb-1">Tools used</p>
        {tools.length === 0 ? (
          <p className="text-surface-400">No tool calls recorded for this run.</p>
        ) : (
          <ul className="space-y-1">
            {tools.map((tool, i) => (
              <li key={`${tool.seq ?? i}-${tool.tool ?? 'tool'}`} className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-surface-200 break-all">{tool.tool || 'not recorded'}</span>
                <span className="capitalize text-surface-500">{tool.status || 'not recorded'}</span>
                {tool.duration_ms != null && (
                  <span className="text-surface-500">{durationText(tool.duration_ms)}</span>
                )}
                {tool.seq != null && (
                  <a href={`#run-step-${tool.seq}`} className="text-primary-400 hover:underline">
                    trace step {tool.seq}
                  </a>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="text-xs">
        <p className="text-surface-500 mb-1">Knowledge citations</p>
        {!citations || citations.length === 0 ? (
          <p className="text-surface-400">No knowledge citations recorded for this run.</p>
        ) : (
          <ol className="space-y-1">
            {citations.map((cite, i) => (
              <li key={cite.n ?? i} className="text-surface-300 break-words">
                [{cite.n ?? i + 1}] {cite.document_name || 'not recorded'}
                {cite.heading ? `, ${cite.heading}` : ''}
              </li>
            ))}
          </ol>
        )}
      </div>

      {validation?.checked && (
        <p
          className={`text-xs flex items-start gap-1.5 ${validation.valid ? 'text-emerald-400' : 'text-red-400'}`}
          data-testid="output-validation"
        >
          {validation.valid ? (
            <CheckCircleIcon size={13} className="mt-0.5 shrink-0" />
          ) : (
            <XCircleIcon size={13} className="mt-0.5 shrink-0" />
          )}
          <span>
            {validation.valid
              ? `Output passed the agent output schema${validation.retries ? ` after ${validation.retries} ${validation.retries === 1 ? 'retry' : 'retries'}` : ''}.`
              : `Output failed the agent output schema: ${(validation.problems || []).join('; ') || 'not recorded'}`}
          </span>
        </p>
      )}
    </div>
  )
}
