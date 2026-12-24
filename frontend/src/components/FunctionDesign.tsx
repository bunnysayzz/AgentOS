/** Function design inspection: score, issues, safety metadata.
 *
 * The report is computed server-side (function_design.py) and rides
 * on every tool row over REST and GraphQL, so this panel shows the
 * same numbers the runtime enforces: read vs write, approval,
 * idempotency and the visible retry policy.
 */

export interface DesignIssue {
  severity: 'error' | 'warning' | 'info'
  code: string
  message: string
  fix: string
}

export interface DesignParameter {
  name: string
  type: string
  required: boolean
  description?: string
  enum?: unknown[] | null
  default?: unknown
}

export interface FunctionDesignReport {
  score: number
  grade: string
  issues: DesignIssue[]
  parameters?: DesignParameter[]
  schema_problems?: string[]
  metadata: {
    access: string
    destructive: boolean
    egress: boolean
    approval: string
    approval_reason?: string | null
    idempotency: string
    strict_arguments: boolean
    error_shape: string
    retry: {
      max_retries: number
      summary: string
    }
  }
}

export function DesignBadge({ design }: { design?: FunctionDesignReport | null }) {
  if (!design) return null
  const tone = design.score >= 85
    ? 'text-emerald-400 bg-emerald-500/10'
    : design.score >= 65
      ? 'text-amber-400 bg-amber-500/10'
      : 'text-red-400 bg-red-500/10'
  return (
    <span
      className={`chip text-[10px] ${tone}`}
      title={`Function design ${design.grade}: ${design.issues.length} issue${design.issues.length === 1 ? '' : 's'}`}
      data-testid="design-badge"
    >
      Design {design.score}
    </span>
  )
}

export default function FunctionDesignPanel({
  design,
  title = 'Function design',
}: {
  design?: FunctionDesignReport | null
  title?: string
}) {
  if (!design) return null
  const meta = design.metadata
  const chips = [
    meta.access === 'write' ? 'Write tool' : 'Read tool',
    meta.approval === 'required' ? 'Approval required' : 'No approval needed',
    meta.egress ? 'Sends data out' : 'Stays local',
    meta.strict_arguments ? 'Strict arguments' : 'Open arguments',
  ]
  return (
    <section className="glass-panel p-5 space-y-3" data-testid="function-design">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h3 className="font-medium">{title}</h3>
        <DesignBadge design={design} />
      </div>
      <p className="text-xs text-surface-500">
        Score {design.score}/100 ({design.grade}). The model picks this tool from its
        name, description and typed schema, so those are checked like a prompt.
      </p>
      <div className="flex flex-wrap gap-1.5">
        {chips.map((chip) => (
          <span key={chip} className="chip text-[10px]">{chip}</span>
        ))}
      </div>
      <dl className="text-xs space-y-1 text-surface-400">
        <div>
          <dt className="inline font-medium text-surface-300">Retry policy: </dt>
          <dd className="inline">{meta.retry.summary}</dd>
        </div>
        <div>
          <dt className="inline font-medium text-surface-300">Idempotency: </dt>
          <dd className="inline">{meta.idempotency}</dd>
        </div>
        <div>
          <dt className="inline font-medium text-surface-300">Errors: </dt>
          <dd className="inline font-mono">{meta.error_shape}</dd>
        </div>
        {meta.approval_reason && (
          <div>
            <dt className="inline font-medium text-surface-300">Approval: </dt>
            <dd className="inline">{meta.approval_reason}</dd>
          </div>
        )}
      </dl>
      {(design.parameters?.length ?? 0) > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-left text-surface-500">
                <th className="py-1 pr-3 font-medium">Parameter</th>
                <th className="py-1 pr-3 font-medium">Type</th>
                <th className="py-1 pr-3 font-medium">Required</th>
                <th className="py-1 font-medium">Description</th>
              </tr>
            </thead>
            <tbody>
              {design.parameters!.map((param) => (
                <tr key={param.name} className="border-t border-surface-700/30 align-top">
                  <td className="py-1.5 pr-3 font-mono">{param.name}</td>
                  <td className="py-1.5 pr-3">
                    {param.type}
                    {param.enum?.length ? ` (${param.enum.join(' | ')})` : ''}
                  </td>
                  <td className="py-1.5 pr-3">{param.required ? 'yes' : 'no'}</td>
                  <td className="py-1.5">{param.description || 'not described'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {(design.schema_problems?.length ?? 0) > 0 && (
        <ul className="text-xs text-red-400 space-y-1">
          {design.schema_problems!.map((problem) => (
            <li key={problem}>Schema: {problem}</li>
          ))}
        </ul>
      )}
      {design.issues.length > 0 ? (
        <ul className="space-y-2">
          {design.issues.map((issue) => (
            <li key={issue.code + issue.message} className="text-xs">
              <span className={issue.severity === 'error'
                ? 'text-red-400 font-medium'
                : issue.severity === 'warning'
                  ? 'text-amber-400 font-medium'
                  : 'text-surface-400 font-medium'}
              >
                {issue.severity}
              </span>
              {' '}{issue.message}{' '}
              <span className="text-surface-500">{issue.fix}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-emerald-400">No design issues. Name, description and schema read clean.</p>
      )}
    </section>
  )
}
