import { describe, expect, it, vi } from 'vitest'

vi.mock('@/api/streaming', () => ({
  buildDemoChatStreamUrl: () => 'http://test/api/v1/demo/chat',
  openStream: vi.fn(),
}))
vi.mock('@/services/api', () => ({ default: { get: vi.fn() } }))

import { openStream } from '@/api/streaming'
import { demoChat } from './demo'

function streamResponse(events: object[], headers: Record<string, string> = {}) {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join('')
  return {
    ok: true,
    headers: { get: (name: string) => headers[name.toLowerCase()] ?? null },
    body: new Response(body).body,
  }
}

describe('demoChat stream receipt (#560)', () => {
  it('terminal event quota and duration win over stale headers', async () => {
    ;(openStream as any).mockResolvedValue(
      streamResponse(
        [
          { type: 'run_started', run_id: 'run-1' },
          {
            type: 'run_completed',
            run_id: 'run-1',
            output: 'pong',
            usage: { total_tokens: 10, cost_usd: 0.0001, duration_ms: 1500 },
            duration_ms: 1500,
            remaining_minute: 0,
            remaining_hour: 8,
          },
        ],
        // Headers were set before the run and can be stale: the
        // post-message counts in the terminal event must win.
        { 'x-demo-chat-remaining-minute': '1', 'x-demo-chat-remaining-hour': '9' },
      ),
    )
    const result = await demoChat('agent-1', [{ role: 'user', content: 'hi' }])
    expect(result.remainingMinute).toBe(0)
    expect(result.remainingHour).toBe(8)
    expect(result.duration_ms).toBe(1500)
    expect(result.usage?.duration_ms).toBe(1500)
  })

  it('missing quota headers do not read as 0 left', async () => {
    ;(openStream as any).mockResolvedValue(
      streamResponse([
        { type: 'run_completed', run_id: 'run-2', output: 'pong', usage: {} },
      ]),
    )
    const result = await demoChat('agent-1', [{ role: 'user', content: 'hi' }])
    expect(result.remainingMinute).toBeUndefined()
    expect(result.remainingHour).toBeUndefined()
  })
})
