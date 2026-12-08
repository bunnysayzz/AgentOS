import { describe, expect, it } from 'vitest'
import { boundRefName, type RefOptions } from './refOptions'

const OPTIONS: RefOptions = {
  agent: [{ id: 'a1', name: 'Web Researcher' }],
  team: [],
  tool: [{ id: 't1', name: 'Slack' }],
  prompt: [],
  workflow: [],
  orchestrator: [],
}

describe('boundRefName', () => {
  it('resolves the bound ref name per node type', () => {
    expect(boundRefName('agent', { agent_id: 'a1' }, OPTIONS)).toBe('Web Researcher')
    expect(boundRefName('tool', { tool_id: 't1' }, OPTIONS)).toBe('Slack')
  })

  it('returns null when nothing is bound, the ref is gone, or the type binds no ref', () => {
    expect(boundRefName('agent', {}, OPTIONS)).toBeNull()
    expect(boundRefName('agent', { agent_id: 'gone' }, OPTIONS)).toBeNull()
    expect(boundRefName('condition', { expression: {} }, OPTIONS)).toBeNull()
  })
})
