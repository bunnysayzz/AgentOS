import type { PublicRun } from '@/components/RunList'

/** CSV for the runs list (#472): cost and quality review outside the
 * app. One row per run, RFC 4180 quoting, spreadsheet formula
 * injection neutralised with a leading apostrophe. */
const COLUMNS = [
  'run_id', 'agent_name', 'status', 'trigger_source', 'created_at',
  'prompt_tokens', 'completion_tokens', 'total_tokens', 'cost_usd',
  'duration_ms', 'outcome', 'outcome_note', 'input', 'output', 'error',
] as const

function cell(value: unknown): string {
  let text = value == null ? '' : String(value)
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

export function runsToCsv(runs: PublicRun[]): string {
  const rows = runs.map((run) => [
    run.run_id,
    run.agent_name ?? '',
    run.status,
    run.trigger_source ?? '',
    run.created_at ?? '',
    run.usage?.prompt_tokens ?? '',
    run.usage?.completion_tokens ?? '',
    run.usage?.total_tokens ?? '',
    run.usage?.cost_usd ?? '',
    run.duration_ms ?? '',
    run.outcome ?? '',
    run.outcome_note ?? '',
    run.input ?? '',
    run.output ?? '',
    run.error_message ?? '',
  ].map(cell).join(','))
  return [COLUMNS.join(','), ...rows].join('\r\n') + '\r\n'
}

export function downloadRunsCsv(runs: PublicRun[]): void {
  const blob = new Blob([runsToCsv(runs)], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `agentos-runs-${new Date().toISOString().slice(0, 10)}.csv`
  a.click()
  URL.revokeObjectURL(url)
}
