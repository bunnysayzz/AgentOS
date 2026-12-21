import { useState } from 'react'

/**
 * Click-to-map: pick a source field instead of hand-writing
 * {{node.field}} template syntax.
 *
 * Sources are real: the trigger (and its form fields), the workflow
 * input, and every upstream node this node is connected from,
 * including scalar fields of that node's last-run or pinned output
 * when one exists. Clicking inserts the exact token the backend
 * renderer resolves (execution_engine._render_template), and the
 * preview under the field resolves tokens against those same
 * last-run values. Unknown tokens stay visible in the preview,
 * same as they stay visible in a run.
 */

export interface MapSource {
  label: string
  token: string
  /** Last-run / pinned value, when one is known. */
  sample?: string
}

interface NodeLike {
  id: string
  data: { name?: string; nodeType?: string }
}

interface EdgeLike {
  source: string
  target: string
}

function scalarFields(
  nodeId: string,
  nodeName: string,
  output: unknown,
  prefix = '',
  depth = 0,
): MapSource[] {
  if (!output || typeof output !== 'object' || Array.isArray(output) || depth > 2) {
    return []
  }
  const out: MapSource[] = []
  for (const [field, value] of Object.entries(output as Record<string, unknown>)) {
    const path = prefix ? `${prefix}.${field}` : field
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      out.push(...scalarFields(nodeId, nodeName, value, path, depth + 1))
    } else if (value !== undefined) {
      out.push({
        label: `${nodeName}: ${path}`,
        token: `{{${nodeId}.${path}}}`,
        sample: Array.isArray(value) ? JSON.stringify(value) : String(value ?? ''),
      })
    }
  }
  return out
}

export function buildMapSources(args: {
  nodes: NodeLike[]
  edges: EdgeLike[]
  currentNodeId: string
  triggerType?: string
  formFields?: { name: string }[]
  /** node id -> last-run or pinned output */
  outputs?: Record<string, unknown>
}): MapSource[] {
  const { nodes, edges, currentNodeId, triggerType, formFields, outputs } = args
  const sources: MapSource[] = []
  if ((triggerType || '').toLowerCase() === 'form' && formFields?.length) {
    for (const f of formFields) {
      sources.push({ label: `Trigger: ${f.name}`, token: `{{trigger.form.${f.name}}}` })
    }
  } else {
    sources.push({ label: 'Trigger input', token: '{{trigger.input}}' })
  }
  sources.push({ label: 'Workflow input', token: '{{input}}' })

  // Upstream ancestors only: mapping from a node that cannot reach
  // this one would resolve to nothing at run time.
  const upstream = new Set<string>()
  const queue = [currentNodeId]
  while (queue.length) {
    const target = queue.shift() as string
    for (const e of edges) {
      if (e.target === target && e.source !== 'trigger' && !upstream.has(e.source)) {
        upstream.add(e.source)
        queue.push(e.source)
      }
    }
  }
  for (const node of nodes) {
    if (!upstream.has(node.id)) continue
    const name = node.data.name || node.id
    const output = outputs?.[node.id]
    const fields = scalarFields(node.id, name, output)
    if (fields.length) {
      sources.push(...fields)
    } else {
      sources.push({
        label: `${name} output`,
        token: `{{${node.id}.response}}`,
        sample: typeof output === 'string' ? output : undefined,
      })
    }
  }
  return sources
}

/** Insert a token into the current value, keeping a readable gap. */
export function insertToken(value: string, token: string): string {
  if (!value) return token
  if (value.endsWith(' ') || value.endsWith('\n')) return value + token
  return `${value} ${token}`
}

/**
 * Resolve tokens against known samples, mirroring the backend
 * renderer: known tokens become their value, unknown tokens stay
 * exactly as typed so a typo is visible before the run.
 */
export function previewTemplate(value: string, sources: MapSource[]): string {
  let out = value
  for (const source of sources) {
    if (source.sample === undefined) continue
    out = out.split(source.token).join(source.sample)
  }
  return out
}

export function hasKnownSample(value: string, sources: MapSource[]): boolean {
  return sources.some((s) => s.sample !== undefined && value.includes(s.token))
}

export default function FieldMapper({
  value,
  sources,
  onInsert,
  fieldKey,
}: {
  value: string
  sources: MapSource[]
  onInsert: (next: string) => void
  fieldKey: string
}) {
  const [open, setOpen] = useState(false)
  if (!sources.length) return null
  const showPreview = value.includes('{{') && hasKnownSample(value, sources)
  return (
    <div className="mt-1.5">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-[11px] text-primary-400 hover:text-primary-300"
        aria-expanded={open}
        data-testid={`map-field-toggle-${fieldKey}`}
      >
        {open ? 'Hide fields' : 'Map a field'}
      </button>
      {open && (
        <div className="flex flex-wrap gap-1.5 mt-1.5" data-testid={`map-field-list-${fieldKey}`}>
          {sources.map((s) => (
            <button
              key={s.token}
              type="button"
              title={s.token}
              onClick={() => onInsert(insertToken(value, s.token))}
              className="chip hover:bg-surface-700 text-[11px]"
              data-testid={`map-field-${fieldKey}-${s.token}`}
            >
              {s.label}
            </button>
          ))}
        </div>
      )}
      {showPreview && (
        <p className="text-[11px] text-surface-500 mt-1" data-testid={`map-preview-${fieldKey}`}>
          Preview from last run: {previewTemplate(value, sources)}
        </p>
      )}
    </div>
  )
}
