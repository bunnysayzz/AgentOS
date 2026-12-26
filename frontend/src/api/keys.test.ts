import { describe, expect, it } from 'vitest'
import { keys } from './keys'

// ─── The guards (T23 F5) ────────────────────────────────────────────
// These tests read the source tree, so a future hand-built key or
// hand-built stream URL fails CI instead of silently re-splitting the
// cache or the stream path. They run under vitest's node fs access.

import { readdirSync, readFileSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const SRC_DIR = join(dirname(fileURLToPath(import.meta.url)), '..')

function sourceFiles(): string[] {
  const out: string[] = []
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir)) {
      const path = join(dir, entry)
      if (statSync(path).isDirectory()) {
        if (entry !== 'node_modules') walk(path)
      } else if (/\.(ts|tsx)$/.test(entry) && !entry.includes('.test.')) {
        out.push(path)
      }
    }
  }
  walk(SRC_DIR)
  return out
}

describe('key factories', () => {
  it('return the exact keys the app used before', () => {
    expect(keys.workspaces).toEqual(['workspaces'])
    expect(keys.workspace('ws-1')).toEqual(['workspace', 'ws-1'])
    expect(keys.agents('ws-1')).toEqual(['agents', 'ws-1'])
    expect(keys.agents()).toEqual(['agents'])
    expect(keys.dashboardStats()).toEqual(['dashboard-stats'])
    expect(keys.dashboardStats('ws-1')).toEqual(['dashboard-stats', 'ws-1'])
    // Auth-scoped form (#423): guest and signed-in stats never share
    // a cache entry.
    expect(keys.dashboardStats('ws-1', 'guest')).toEqual(['dashboard-stats', 'ws-1', 'guest'])
    expect(keys.dashboardStats(null, 'user:u1')).toEqual(['dashboard-stats', null, 'user:u1'])
    expect(keys.telemetryEvents('ws-1')).toEqual(['telemetry-events', 'ws-1'])
    expect(keys.telemetryEvents('ws-1', 'error', 'run-1')).toEqual([
      'telemetry-events', 'ws-1', 'error', 'run-1',
    ])
    expect(keys.tools('ws-1')).toEqual(['tools', 'ws-1'])
    expect(keys.tools('ws-1', true)).toEqual(['tools', 'ws-1', true])
    expect(keys.artifacts('ws-1', 'text/plain')).toEqual(['artifacts', 'ws-1', 'text/plain'])
    expect(keys.mcpModels()).toEqual(['mcp-models'])
    expect(keys.mcpModels('openai')).toEqual(['mcp-models', 'openai'])
    expect(keys.runSchedules('ws-1', 'agent', 'a-1')).toEqual([
      'run-schedules', 'ws-1', 'agent', 'a-1',
    ])
    expect(keys.abTests('ws-1')).toEqual(['ab-tests', 'ws-1'])
    expect(keys.testPreflight('ws-1', 'wf-1')).toEqual(['test-preflight', 'ws-1', 'wf-1'])
    expect(keys.profile).toEqual(['profile'])
    expect(keys.demoWorkspace).toEqual(['demo-workspace'])
    expect(keys.domainInWorkspace('agents', 'ws-1')).toEqual(['agents', 'ws-1'])
    expect(keys.domain('agents')).toEqual(['agents'])
    expect(keys.memorySearch('ws-1', 'refund')).toEqual(['memory-search', 'ws-1', 'refund'])
    expect(keys.memorySearchPrefix('ws-1')).toEqual(['memory-search', 'ws-1'])
  })

  it('no hand-built queryKey literal survives outside api/keys.ts', () => {
    // Every useQuery / invalidateQueries / setQueryData / getQueryData
    // must go through a factory. A literal here means the reader and
    // the invalidator can drift apart again.
    const offenders: string[] = []
    for (const file of sourceFiles()) {
      if (file.endsWith('/api/keys.ts')) continue
      const text = readFileSync(file, 'utf8')
      // queryKey: [ ... ] anywhere: useQuery or invalidateQueries
      // with a hand-built array instead of a factory.
      const hits = text.match(/queryKey\s*:\s*\[/g)
      if (hits) offenders.push(`${file}: ${hits.join(', ')}`)
      // setQueryData/getQueryData called with a bare array literal.
      const bare = text.match(/(setQueryData|getQueryData)\(\s*\[/g)
      if (bare) offenders.push(`${file}: ${bare.join(', ')}`)
    }
    expect(offenders).toEqual([])
  })

  it('no hand-built stream URL survives outside api/streaming.ts', () => {
    // Only the streaming helper may build a run stream URL, and only
    // the GraphQL client may call fetch for anything else. A second
    // fetch( in a page means a second stream path. The regex needs the
    // paren right after the name: prose like "fetch (and ...)" in a
    // comment is not a call.
    const offenders: string[] = []
    for (const file of sourceFiles()) {
      if (file.endsWith('/api/streaming.ts')) continue
      if (file.endsWith('/services/graphql.ts')) continue
      const text = readFileSync(file, 'utf8')
      if (/\bfetch\(/.test(text)) offenders.push(file)
    }
    expect(offenders).toEqual([])
  })
})
