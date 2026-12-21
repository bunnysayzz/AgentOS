import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import FieldMapper, {
  buildMapSources,
  insertToken,
  previewTemplate,
} from './FieldMapper'

const nodes = [
  { id: 'trigger', data: { name: 'Trigger', nodeType: 'trigger' } },
  { id: 'node-1', data: { name: 'Research', nodeType: 'agent' } },
  { id: 'node-2', data: { name: 'Writer', nodeType: 'agent' } },
  { id: 'node-3', data: { name: 'Unrelated', nodeType: 'agent' } },
]
const edges = [
  { source: 'trigger', target: 'node-1' },
  { source: 'node-1', target: 'node-2' },
]

describe('buildMapSources', () => {
  it('offers trigger form fields and upstream outputs only', () => {
    const sources = buildMapSources({
      nodes,
      edges,
      currentNodeId: 'node-2',
      triggerType: 'form',
      formFields: [{ name: 'email' }],
      outputs: { 'node-1': { response: 'draft', score: 7 } },
    })
    const tokens = sources.map((s) => s.token)
    expect(tokens).toContain('{{trigger.form.email}}')
    expect(tokens).toContain('{{input}}')
    expect(tokens).toContain('{{node-1.response}}')
    expect(tokens).toContain('{{node-1.score}}')
    expect(tokens.join(' ')).not.toContain('node-3')
    expect(sources.find((s) => s.token === '{{node-1.score}}')?.sample).toBe('7')
  })

  it('falls back to node response without a last run', () => {
    const sources = buildMapSources({
      nodes, edges, currentNodeId: 'node-2', triggerType: 'manual',
    })
    expect(sources.map((s) => s.token)).toContain('{{trigger.input}}')
    expect(sources.map((s) => s.token)).toContain('{{node-1.response}}')
  })
})

describe('insertToken and previewTemplate', () => {
  it('inserts with a readable gap', () => {
    expect(insertToken('', '{{input}}')).toBe('{{input}}')
    expect(insertToken('Hello', '{{input}}')).toBe('Hello {{input}}')
    expect(insertToken('Hello ', '{{input}}')).toBe('Hello {{input}}')
  })

  it('preview resolves known samples and leaves typos visible', () => {
    const sources = [
      { label: 'Score', token: '{{node-1.score}}', sample: '7' },
    ]
    expect(previewTemplate('Score {{node-1.score}} {{nope.x}}', sources)).toBe(
      'Score 7 {{nope.x}}',
    )
  })
})

describe('FieldMapper', () => {
  it('clicking a source inserts its token', async () => {
    const user = userEvent.setup()
    const onInsert = vi.fn()
    render(
      <FieldMapper
        value="Mail"
        sources={[{ label: 'Trigger: email', token: '{{trigger.form.email}}' }]}
        onInsert={onInsert}
        fieldKey="input"
      />,
    )
    await user.click(screen.getByTestId('map-field-toggle-input'))
    await user.click(screen.getByText('Trigger: email'))
    expect(onInsert).toHaveBeenCalledWith('Mail {{trigger.form.email}}')
  })
})
