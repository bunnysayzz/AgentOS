import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import ItemIcon, { pickItemIcon } from './ItemIcon'

describe('ItemIcon', () => {
  it('varies agent icons by category', () => {
    expect(pickItemIcon('agent', 'Support Hero')[0]).toBe('message')
    expect(pickItemIcon('agent', 'Research Analyst')[0]).toBe('compass')
    expect(pickItemIcon('agent', 'Code Reviewer')[0]).toBe('code')
    expect(pickItemIcon('agent', 'Brief Writer')[0]).toBe('file')
  })

  it('varies workflow icons by trigger', () => {
    expect(pickItemIcon('workflow', 'Nightly sync', 'schedule')[0]).toBe('calendar')
    expect(pickItemIcon('workflow', 'On signup', 'webhook')[0]).toBe('webhook')
    expect(pickItemIcon('workflow', 'Approval flow', 'manual')[0]).toBe('shield')
    expect(pickItemIcon('workflow', 'Plain flow', 'manual')[0]).toBe('play')
  })

  it('varies prompt icons by category', () => {
    expect(pickItemIcon('prompt', 'Email drafter', 'email_drafter')[0]).toBe('mail')
    expect(pickItemIcon('prompt', 'Data summary', 'data_summary')[0]).toBe('chart')
  })

  it('varies tool icons by type', () => {
    expect(pickItemIcon('tool', 'Ping', 'webhook')[0]).toBe('webhook')
    expect(pickItemIcon('tool', 'Fetch page', 'http')[0]).toBe('globe')
    expect(pickItemIcon('tool', 'Server tool', 'mcp')[0]).toBe('cpu')
    expect(pickItemIcon('tool', 'Built in', 'builtin')[0]).toBe('code')
    expect(pickItemIcon('tool', 'Query', 'database')[0]).toBe('database')
    // Keyword wins over the generic builtin type (#458).
    expect(pickItemIcon('tool', 'Web Search', 'builtin')[0]).toBe('compass')
    expect(pickItemIcon('tool', 'Send Email', 'builtin')[0]).toBe('mail')
    expect(pickItemIcon('tool', 'Calculator', 'builtin', 'does maths')[0]).toBe('code')
  })

  it('plain items of one kind do not all share one glyph', () => {
    const names = ['Alpha', 'Beta', 'Gamma', 'Delta', 'Epsilon', 'Zeta']
    const icons = new Set(names.map((n) => pickItemIcon('agent', n)[0]))
    expect(icons.size).toBeGreaterThan(1)
  })

  it('renders the picked icon with its name exposed', () => {
    const { container } = render(
      <ItemIcon kind="tool" name="Ping" category="webhook" />,
    )
    expect(container.querySelector('[data-icon="webhook"]')).not.toBeNull()
  })
})
