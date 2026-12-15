import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { LogoLoader } from './LogoLoader'

describe('LogoLoader', () => {
  it('shows liquid inside the logo outline, not a full solid logo', () => {
    const { container } = render(<LogoLoader />)
    expect(screen.getByRole('status', { name: 'Loading' })).toBeTruthy()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('.logo-loader__liquid')).toBeTruthy()
    expect(container.querySelector('.logo-loader')?.getAttribute('data-variant')).toBe('liquid')
  })

  it('supports sweep and icons variants without spinning classes', () => {
    for (const variant of ['sweep', 'icons'] as const) {
      const { container, unmount } = render(<LogoLoader variant={variant} label="Please wait" />)
      expect(screen.getByRole('status', { name: 'Please wait' })).toBeTruthy()
      expect(container.innerHTML).not.toContain('animate-spin')
      expect(container.querySelectorAll('.logo-loader__tile')).toHaveLength(5)
      unmount()
    }
  })
})
