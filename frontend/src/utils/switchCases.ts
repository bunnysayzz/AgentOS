/** Switch node `cases`: the shape the renderer, the client validator
    and the backend all expect is an array of { label, expression }
    objects, but the inspector field is free-form JSON, so an object
    lands in config easily (the old placeholder even suggested "{}").
    Normalize any shape into the array form so a stray object can never
    crash the card render with "(cases || []).map is not a function".
    - array: kept, dropping non-object entries; `condition` is accepted
      as an alias for `expression` (the form users actually type).
    - single case object { label, ... }: wrapped in an array.
    - label map { approved: "<expr>", ... }: one case per entry.
    - anything else (including {}): empty array, i.e. "no cases". */

export interface SwitchCase {
  label: string
  expression?: unknown
  [key: string]: unknown
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function toCase(entry: Record<string, unknown>): SwitchCase | null {
  const label = entry.label
  if (typeof label !== 'string' || label.trim() === '') return null
  const expression = 'expression' in entry ? entry.expression : entry.condition
  return { ...entry, label, expression }
}

export function normalizeSwitchCases(value: unknown): SwitchCase[] {
  if (Array.isArray(value)) {
    const out: SwitchCase[] = []
    for (const entry of value) {
      if (!isRecord(entry)) continue
      const c = toCase(entry)
      if (c) out.push(c)
    }
    return out
  }
  if (!isRecord(value)) return []
  if ('label' in value) {
    const c = toCase(value)
    return c ? [c] : []
  }
  const out: SwitchCase[] = []
  for (const [label, expression] of Object.entries(value)) {
    out.push({ label, expression })
  }
  return out
}
