import { describe, expect, it } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import { patchListCachesByPrefix, prependRunToListCache, removeFromListCache, upsertInListCache } from './cachePatch'

describe('cachePatch (#499)', () => {
  it('removes and upserts list rows at once', () => {
    const qc = new QueryClient()
    qc.setQueryData(['items', 'ws'], [{ id: 'a' }, { id: 'b' }])
    removeFromListCache<{ id: string }>(qc, ['items', 'ws'], (r) => r.id === 'a')
    expect(qc.getQueryData(['items', 'ws'])).toEqual([{ id: 'b' }])
    upsertInListCache(qc, ['items', 'ws'], { id: 'b', name: 'B2' } as { id: string })
    upsertInListCache(qc, ['items', 'ws'], { id: 'c' })
    expect(qc.getQueryData(['items', 'ws'])).toEqual([
      { id: 'b', name: 'B2' },
      { id: 'c' },
    ])
  })

  it('prepends a just-started run and dedupes by id (#532)', () => {
    const qc = new QueryClient()
    qc.setQueryData(['wf-executions', 'w1'], [{ id: 'old', status: 'completed' }])
    prependRunToListCache(qc, ['wf-executions', 'w1'], { id: 'new', status: 'running' })
    expect(qc.getQueryData(['wf-executions', 'w1'])).toEqual([
      { id: 'new', status: 'running' },
      { id: 'old', status: 'completed' },
    ])
    prependRunToListCache(qc, ['wf-executions', 'w1'], { id: 'new', status: 'completed' })
    expect(qc.getQueryData(['wf-executions', 'w1'])).toEqual([
      { id: 'new', status: 'completed' },
      { id: 'old', status: 'completed' },
    ])
    // No cache yet: the row still lands instead of fake-empty.
    prependRunToListCache(qc, ['wf-executions', 'w2'], { id: 'only', status: 'running' })
    expect(qc.getQueryData(['wf-executions', 'w2'])).toEqual([{ id: 'only', status: 'running' }])
  })

  it('patches every cached search term under a prefix', () => {
    const qc = new QueryClient()
    qc.setQueryData(['memory-search', 'ws', 'cat'], [{ id: 'e1' }, { id: 'e2' }])
    qc.setQueryData(['memory-search', 'ws', 'dog'], [{ id: 'e1' }])
    patchListCachesByPrefix<{ id: string }>(qc, ['memory-search', 'ws'], (rows) =>
      rows.filter((r) => r.id !== 'e1'),
    )
    expect(qc.getQueryData(['memory-search', 'ws', 'cat'])).toEqual([{ id: 'e2' }])
    expect(qc.getQueryData(['memory-search', 'ws', 'dog'])).toEqual([])
  })
})
