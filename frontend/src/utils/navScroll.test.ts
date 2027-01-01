import { describe, expect, it } from 'vitest'
import { nextNavScrollTop } from './navScroll'

// Nav viewport: top 100, bottom 500. Rows are 36px tall.
const nav = { top: 100, bottom: 500 }

describe('nextNavScrollTop (#526)', () => {
  it('preserves the position when the active item is fully visible', () => {
    expect(nextNavScrollTop(240, nav, { top: 200, bottom: 236 })).toBe(240)
  })

  it('reveals the active item when partially clipped at the bottom edge (#549)', () => {
    // Item bottom 518 must land at 492 (bottom edge minus 8 spare).
    expect(nextNavScrollTop(240, nav, { top: 482, bottom: 518 })).toBe(266)
  })

  it('reveals the active item when partially clipped at the top edge (#549)', () => {
    // Item top 82 must land at 108 (top edge plus 8 spare).
    expect(nextNavScrollTop(240, nav, { top: 82, bottom: 118 })).toBe(214)
  })

  it('scrolls the minimum amount when the active item is fully below', () => {
    // Item bottom 636 must land at 492 (bottom edge minus 8 spare).
    expect(nextNavScrollTop(240, nav, { top: 600, bottom: 636 })).toBe(384)
  })

  it('scrolls the minimum amount when the active item is fully above', () => {
    // Item top 20 must land at 108 (top edge plus 8 spare).
    expect(nextNavScrollTop(240, nav, { top: 20, bottom: 56 })).toBe(152)
  })

  it('never moves when the nav has no layout yet', () => {
    expect(nextNavScrollTop(120, { top: 0, bottom: 0 }, { top: 0, bottom: 0 })).toBe(120)
  })

  it('never scrolls above zero', () => {
    expect(nextNavScrollTop(10, nav, { top: -80, bottom: -44 })).toBe(0)
  })
})
