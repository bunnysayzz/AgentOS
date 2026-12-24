import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * Shared overlay behaviour for every panel in the app (chat, modal,
 * drawer, alert). One stack manager owns the rules so no dialog hand
 * rolls its own copy again:
 *
 * - only the top panel answers Escape, backdrop clicks and Tab
 * - at most two panels stack; a third is refused (its onClose fires so
 *   caller state stays consistent instead of rendering a dead layer)
 * - body scroll lock is refcounted and restores the exact prior values
 * - focus moves into the panel on open, traps while open, and returns
 *   to the trigger element on close
 * - dirty panels ask before discarding; loading panels refuse close
 */

export const MAX_OVERLAY_STACK = 2

interface OverlayEntry {
  id: number
}

const stack: OverlayEntry[] = []
let nextId = 1

let scrollLockCount = 0
let priorOverflow = ''
let priorOverscroll = ''
let priorRootOverflow = ''
let priorRootOverscroll = ''

function acquireScrollLock() {
  if (scrollLockCount === 0) {
    priorOverflow = document.body.style.overflow
    priorOverscroll = document.body.style.overscrollBehavior
    // The page scroller is documentElement in standards mode, so
    // locking body alone still let the page behind scroll.
    priorRootOverflow = document.documentElement.style.overflow
    priorRootOverscroll = document.documentElement.style.overscrollBehavior
    document.body.style.overflow = 'hidden'
    document.body.style.overscrollBehavior = 'none'
    document.documentElement.style.overflow = 'hidden'
    document.documentElement.style.overscrollBehavior = 'none'
  }
  scrollLockCount += 1
}

function releaseScrollLock() {
  scrollLockCount = Math.max(0, scrollLockCount - 1)
  if (scrollLockCount === 0) {
    document.body.style.overflow = priorOverflow
    document.body.style.overscrollBehavior = priorOverscroll
    document.documentElement.style.overflow = priorRootOverflow
    document.documentElement.style.overscrollBehavior = priorRootOverscroll
  }
}

/** Current stack depth, exported for tests and diagnostics. */
export function overlayStackSize() {
  return stack.length
}

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'

function focusableIn(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter((el) => {
    if (el.getAttribute('aria-hidden') === 'true') return false
    const style = window.getComputedStyle(el)
    return style.display !== 'none' && style.visibility !== 'hidden'
  })
}

export type OverlayCloseSource = 'escape' | 'backdrop' | 'close-button' | 'swipe' | 'programmatic'

export interface UseOverlayOptions {
  onClose: () => void
  /** Unsaved work inside: Escape/backdrop/close ask before discarding. */
  isDirty?: boolean
  /** Work in flight: every close path is refused until it settles. */
  loading?: boolean
  /** Backdrop click dismisses. Alerts set this false. Default true. */
  dismissible?: boolean
  /**
   * Where focus lands on open: a CSS selector inside the panel
   * (e.g. '[data-autofocus]' for a composer, '[data-safe-action]' for
   * the safe button of a destructive alert), 'first-field' for the
   * first form field, or 'first' for the first focusable element.
   */
  initialFocus?: string
}

export interface UseOverlayResult {
  panelRef: React.RefObject<HTMLDivElement | null>
  /** 0-based position in the stack; drives z-index. */
  depth: number
  isTop: boolean
  /** True when a third panel was refused by the stack cap. */
  refused: boolean
  /** True while the dirty-discard prompt is showing. */
  confirmingDiscard: boolean
  /** Ask to close through the guards. Returns true if it closed. */
  requestClose: (source: OverlayCloseSource) => boolean
  /** Discard prompt: keep editing. */
  keepEditing: () => void
  /** Discard prompt: throw the work away and close. */
  discardAndClose: () => void
}

export function useOverlay({
  onClose,
  isDirty = false,
  loading = false,
  dismissible = true,
  initialFocus = 'first',
}: UseOverlayOptions): UseOverlayResult {
  const panelRef = useRef<HTMLDivElement | null>(null)
  const [depth, setDepth] = useState(0)
  const [refused, setRefused] = useState(false)
  const [confirmingDiscard, setConfirmingDiscard] = useState(false)

  // Latest props for the document-level key handler, which is bound
  // once per mount and must never act on stale guards.
  const guardsRef = useRef({ onClose, isDirty, loading, dismissible })
  guardsRef.current = { onClose, isDirty, loading, dismissible }
  const confirmingRef = useRef(false)
  confirmingRef.current = confirmingDiscard

  const requestClose = useCallback((source: OverlayCloseSource): boolean => {
    const guards = guardsRef.current
    if (guards.loading) return false
    if (source === 'backdrop' && !guards.dismissible) return false
    if (guards.isDirty && !confirmingRef.current) {
      setConfirmingDiscard(true)
      return false
    }
    guards.onClose()
    return true
  }, [])

  const keepEditing = useCallback(() => {
    setConfirmingDiscard(false)
    // Put focus back where the work is, not on the prompt button.
    const root = panelRef.current
    if (root) {
      const field = root.querySelector<HTMLElement>(
        'textarea:not([disabled]), input:not([disabled]), select:not([disabled])',
      )
      ;(field ?? focusableIn(root)[0] ?? root).focus({ preventScroll: true })
    }
  }, [])

  const discardAndClose = useCallback(() => {
    if (guardsRef.current.loading) return
    setConfirmingDiscard(false)
    guardsRef.current.onClose()
  }, [])

  useEffect(() => {
    if (stack.length >= MAX_OVERLAY_STACK) {
      setRefused(true)
      guardsRef.current.onClose()
      return
    }

    const entry: OverlayEntry = { id: nextId++ }
    stack.push(entry)
    setDepth(stack.length - 1)
    acquireScrollLock()

    const trigger =
      document.activeElement instanceof HTMLElement ? document.activeElement : null

    const root = panelRef.current
    if (root) {
      let target: HTMLElement | null = null
      if (initialFocus === 'first-field') {
        target = root.querySelector<HTMLElement>(
          'textarea:not([disabled]), input:not([disabled]), select:not([disabled])',
        )
      } else if (initialFocus !== 'first') {
        target = root.querySelector<HTMLElement>(initialFocus)
      }
      target ??= focusableIn(root)[0] ?? root
      target.focus({ preventScroll: true })
    }

    const isTopEntry = () => stack[stack.length - 1] === entry

    const onKeyDown = (e: KeyboardEvent) => {
      if (!isTopEntry()) return
      if (e.key === 'Escape') {
        e.preventDefault()
        e.stopPropagation()
        requestClose('escape')
        return
      }
      if (e.key !== 'Tab') return
      const panel = panelRef.current
      if (!panel) return
      const items = focusableIn(panel)
      if (items.length === 0) {
        e.preventDefault()
        panel.focus({ preventScroll: true })
        return
      }
      const first = items[0]
      const last = items[items.length - 1]
      const active = document.activeElement
      if (e.shiftKey && (active === first || !panel.contains(active))) {
        e.preventDefault()
        last.focus({ preventScroll: true })
      } else if (!e.shiftKey && (active === last || !panel.contains(active))) {
        e.preventDefault()
        first.focus({ preventScroll: true })
      }
    }
    document.addEventListener('keydown', onKeyDown, true)

    return () => {
      document.removeEventListener('keydown', onKeyDown, true)
      const idx = stack.indexOf(entry)
      if (idx !== -1) stack.splice(idx, 1)
      releaseScrollLock()
      // Return focus to the trigger when it is still on the page and
      // focus is not already somewhere deliberate outside the panel.
      if (trigger && trigger.isConnected) {
        const active = document.activeElement
        if (!active || active === document.body || panelRef.current?.contains(active)) {
          trigger.focus({ preventScroll: true })
        }
      }
    }
    // Mount-only: stack membership, scroll lock and initial focus are
    // open/close concerns. Guard changes flow through guardsRef.
  }, [])

  // Dirty state cleared by the caller (saved) while the prompt is up:
  // the prompt no longer means anything, drop it.
  useEffect(() => {
    if (!isDirty && confirmingDiscard) setConfirmingDiscard(false)
  }, [isDirty, confirmingDiscard])

  return {
    panelRef,
    depth,
    isTop: depth === stack.length - 1,
    refused,
    confirmingDiscard,
    requestClose,
    keepEditing,
    discardAndClose,
  }
}
