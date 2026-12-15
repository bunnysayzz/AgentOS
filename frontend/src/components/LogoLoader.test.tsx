import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { LogoLoader } from './LogoLoader'

describe('LogoLoader', () => {
  it('uses the actual logo image, revealed by liquid, no redrawn outline', () => {
    const { container } = render(<LogoLoader />)
    expect(screen.getByRole('status', { name: 'Loading' })).toBeTruthy()
    const images = container.querySelectorAll('image')
    expect(images).toHaveLength(2)
    images.forEach((img) => expect(img.getAttribute('href')).toBe('/logo.png'))
    expect(container.querySelector('.logo-loader__liquid')).toBeTruthy()
    expect(container.querySelector('.logo-loader__ghost')).toBeTruthy()
    // no traced alternative: no stroke paths, no tiles, no spin
    expect(container.querySelectorAll('path')).toHaveLength(1)
    expect(container.innerHTML).not.toContain('animate-spin')
    expect(container.innerHTML).not.toContain('logo-loader__tile')
  })
})
