import { describe, expect, it } from 'vitest'
import { agentDiffRows } from './AgentSkills'

describe('agentDiffRows', () => {
  it('booleans read On/Off and false equals unset (#458)', () => {
    const rows = agentDiffRows(
      { id: 'a', name: 'A', config: { knowledge_enabled: false } },
      { id: 'b', name: 'B', config: {} },
    )
    const knowledge = rows.find((r) => r.field === 'Knowledge')
    expect(knowledge?.left).toBe('Off')
    expect(knowledge?.right).toBe('Off')
    expect(knowledge?.changed).toBe(false)

    const on = agentDiffRows(
      { id: 'a', name: 'A', config: { knowledge_enabled: true } },
      { id: 'b', name: 'B', config: {} },
    ).find((r) => r.field === 'Knowledge')
    expect(on?.left).toBe('On')
    expect(on?.changed).toBe(true)
  })

  it('tools show a count or names, never raw ids, but diff on the set', () => {
    const uuid = '123e4567-e89b-12d3-a456-426614174000'
    const rows = agentDiffRows(
      { id: 'a', name: 'A', tool_ids: [uuid] },
      { id: 'b', name: 'B', tool_ids: ['other-id'] },
    )
    const tools = rows.find((r) => r.field === 'Tools')
    expect(tools?.left).toBe('1 tool')
    expect(tools?.right).toBe('1 tool')
    expect(tools?.left).not.toContain(uuid)
    // Same count, different tool: still a real change.
    expect(tools?.changed).toBe(true)

    const named = agentDiffRows(
      { id: 'a', name: 'A', tool_ids: [uuid, 'x'], tool_names: ['Weather', 'Search'] },
      { id: 'b', name: 'B', tool_ids: [] },
    ).find((r) => r.field === 'Tools')
    expect(named?.left).toBe('Weather, Search')
    expect(named?.right).toBe('none')
  })
})
