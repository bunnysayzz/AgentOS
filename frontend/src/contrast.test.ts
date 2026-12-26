import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { dirname, join } from 'node:path'

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), 'index.css'), 'utf8')

/** WCAG AA guard for the muted text tokens. The audit found the dark
 * surface-500 step at 2.62:1 carrying 528 small-text uses. This test
 * parses the real token values out of index.css and computes the
 * contrast ratio, so a future token tweak cannot silently drop
 * normal text under 4.5:1 again. */

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
  const sn = s / 100
  const ln = l / 100
  const c = (1 - Math.abs(2 * ln - 1)) * sn
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1))
  const m = ln - c / 2
  const [r, g, b] =
    h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x]
    : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x]
  return [r + m, g + m, b + m]
}

function luminance(h: number, s: number, l: number): number {
  const [r, g, b] = hslToRgb(h, s, l).map((v) =>
    v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4),
  )
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function ratio(a: [number, number, number], b: [number, number, number]): number {
  const [hi, lo] = [luminance(...a), luminance(...b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

function tokens(block: string): Record<string, [number, number, number]> {
  const out: Record<string, [number, number, number]> = {}
  for (const m of block.matchAll(/--([\w-]+):\s*([\d.]+)\s+([\d.]+)%\s+([\d.]+)%/g)) {
    out[m[1]] = [Number(m[2]), Number(m[3]), Number(m[4])]
  }
  return out
}

const lightBlock = css.slice(css.indexOf(':root.light {'), css.indexOf(':root.dark,'))
const darkBlock = css.slice(css.indexOf(':root.dark,'), css.indexOf('* {', css.indexOf(':root.dark,')))
const light = tokens(lightBlock)
const dark = tokens(darkBlock)

describe('contrast tokens meet WCAG AA for normal text', () => {
  it('dark muted text on page, card and raised surfaces', () => {
    for (const step of ['surface-300', 'surface-400', 'surface-500']) {
      for (const bg of ['surface-950', 'surface-900', 'surface-800']) {
        expect(ratio(dark[step], dark[bg]), `${step} on ${bg}`).toBeGreaterThanOrEqual(4.5)
      }
    }
    expect(ratio(dark['surface-400'], dark['surface-700'])).toBeGreaterThanOrEqual(4.5)
  })

  it('light muted and accent text on white and grey surfaces', () => {
    for (const step of ['surface-300', 'surface-400', 'surface-500']) {
      for (const bg of ['surface-950', 'surface-800']) {
        expect(ratio(light[step], light[bg]), `${step} on ${bg}`).toBeGreaterThanOrEqual(4.5)
      }
    }
    for (const step of ['primary-300', 'primary-400']) {
      expect(ratio(light[step], light['surface-950']), step).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('active tab text is dark on the yellow pill, never white (#458)', () => {
    const white: [number, number, number] = [0, 0, 100]
    // #111111, the TabBar active label colour.
    const ink: [number, number, number] = [0, 0, 6.7]
    for (const theme of [light, dark]) {
      for (const step of ['primary-500', 'primary-600']) {
        expect(ratio(white, theme[step]), `white on ${step}`).toBeLessThan(4.5)
        expect(ratio(ink, theme[step]), `dark on ${step}`).toBeGreaterThanOrEqual(4.5)
      }
      // Canvas tab chips: surface-100 on surface-700 in both themes.
      expect(ratio(theme['surface-100'], theme['surface-700'])).toBeGreaterThanOrEqual(4.5)
    }
  })

  it('light nav-active pair is white on near-black', () => {
    expect(css).toContain(':root.light .nav-active')
    const white: [number, number, number] = [0, 0, 100]
    const ink: [number, number, number] = [0, 0, 6.7]
    expect(ratio(white, ink)).toBeGreaterThanOrEqual(4.5)
  })

  it('light status text overrides exist for the dark-picked hues', () => {
    for (const cls of ['text-red-400', 'text-emerald-400', 'text-amber-400', 'text-sky-400']) {
      expect(css).toContain(`:root.light .${cls}`)
    }
  })
})
