import { describe, expect, it } from 'vitest'
import { truncateAtWord } from './truncate'

describe('truncateAtWord', () => {
  it('returns short text unchanged', () => {
    expect(truncateAtWord('Write a code file', 60)).toBe('Write a code file')
  })

  it('returns text at the limit unchanged', () => {
    expect(truncateAtWord('abc def', 7)).toBe('abc def')
  })

  it('cuts at a word boundary with an ellipsis, never mid-word', () => {
    expect(truncateAtWord('Write a code file into the workspace as a downloadable artifact', 60)).toBe(
      'Write a code file into the workspace as a downloadable…',
    )
  })

  it('hard-cuts a single long word with an ellipsis', () => {
    expect(truncateAtWord('a'.repeat(100), 60)).toBe(`${'a'.repeat(60)}…`)
  })
})
