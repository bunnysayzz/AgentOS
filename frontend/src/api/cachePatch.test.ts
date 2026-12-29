import { describe, expect, it } from 'vitest'
import { QueryClient } from '@tanstack/react-query'
import { patchListCachesByPrefix, removeFromListCache, upsertInListCache } from './cachePatch'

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
