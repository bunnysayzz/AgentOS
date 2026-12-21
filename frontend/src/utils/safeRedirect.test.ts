import { describe, expect, it } from 'vitest'
import { safeRedirectPath } from './safeRedirect'

describe('safeRedirectPath', () => {
  it('keeps internal paths', () => {
    expect(safeRedirectPath('/dashboard')).toBe('/dashboard')
    expect(safeRedirectPath('/invite/abc?x=1')).toBe('/invite/abc?x=1')
  })
  it('rejects cross-origin tricks', () => {
    for (const bad of [
      '//evil.example',
      '/\\evil.example',
      '\\\\evil.example',
      'https://evil.example',
      'javascript:alert(1)',
      ' /dashboard',
      '/dash\\board',
      '',
      null,
      undefined,
    ]) {
      expect(safeRedirectPath(bad as string | null)).toBeNull()
    }
  })
})
