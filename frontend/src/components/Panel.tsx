import { useEffect, useRef, type ReactNode, type TouchEvent } from 'react'
import { useOverlay } from '@/hooks/useOverlay'
import { cn } from '@/utils/cn'
import { MaximizeIcon, MinimizeIcon, XIcon } from '@/components/Icons'

/**
 * The one panel shell for the whole app. Function first:
 *
 * - chat: right panel on desktop (420px, expandable to 720px), bottom
 *   sheet on phone. Context behind stays visible.
 * - drawer: 480px right panel for viewing/editing one record.
 * - modal: short focused form, 400/480/560px, bottom sheet on phone.
 * - alert: centered decision, backdrop click never dismisses, focus
 *   lands on the safe action.
 *
 * Every variant gets the useOverlay rules: only the top panel answers
 * Escape/backdrop/Tab, focus traps and returns to the trigger, body
 * scroll locks, dirty work asks before discarding, loading refuses
 * close. Header and footer stay put; only the body scrolls. Motion is
 * transform/opacity only, 160-200ms, off under prefers-reduced-motion.
 */

export type PanelVariant = 'chat' | 'drawer' | 'modal' | 'alert'
export type PanelSize = 'sm' | 'md' | 'lg'

export interface PanelProps {
  variant: PanelVariant
  onClose: () => void
  title?: string
  subtitle?: string
  /** Custom header content (icon + title block). Replaces title/subtitle. */
  header?: ReactNode
  /** Extra header buttons, rendered before expand/close. */
  headerActions?: ReactNode
  footer?: ReactNode
  children: ReactNode
  /** Modal width step. Ignored by chat/drawer/alert. */
  size?: PanelSize
  /** Chat only: wide state (720px) and its toggle. */
  expanded?: boolean
  onToggleExpand?: () => void
  /** Unsaved work: Escape/backdrop/close ask before discarding. */
  isDirty?: boolean
  /** Work in flight: close paths refuse until it settles. */
  loading?: boolean
  ariaLabel?: string
  /** Selector inside the panel, 'first-field', or 'first'. Per variant default. */
  initialFocus?: string
  /** False when children own their scroll region (chat messages). */
  scrollBody?: boolean
  bodyClassName?: string
  panelClassName?: string
  /** On the backdrop root (legacy CreateModal placement). */
  testId?: string
  /** On the panel element itself. */
  panelTestId?: string
  closeLabel?: string
}

const MODAL_WIDTH: Record<PanelSize, string> = {
  sm: 'sm:max-w-[400px]',
  md: 'sm:max-w-[480px]',
  lg: 'sm:max-w-[560px]',
}

const DEFAULT_FOCUS: Record<PanelVariant, string> = {
  chat: '[data-autofocus]',
  drawer: 'first-field',
  modal: 'first-field',
  alert: '[data-safe-action]',
}

export default function Panel({
  variant,
  onClose,
  title,
  subtitle,
  header,
  headerActions,
  footer,
  children,
  size = 'md',
  expanded = false,
  onToggleExpand,
  isDirty = false,
  loading = false,
  ariaLabel,
  initialFocus,
  scrollBody = true,
  bodyClassName,
  panelClassName,
  testId,
  panelTestId,
  closeLabel = 'Close',
}: PanelProps) {
  const overlay = useOverlay({
    onClose,
    isDirty,
    loading,
    dismissible: variant !== 'alert',
    initialFocus: initialFocus ?? DEFAULT_FOCUS[variant],
  })
  const keepEditingRef = useRef<HTMLButtonElement | null>(null)

  // The discard prompt takes focus on its safe choice, without
  // scrolling anything behind it.
  useEffect(() => {
    if (overlay.confirmingDiscard) {
      keepEditingRef.current?.focus({ preventScroll: true })
    }
  }, [overlay.confirmingDiscard])

  // Phone bottom-sheet swipe-to-dismiss. The transform follows the
  // finger through rAF + direct style writes (no re-render per move),
  // snaps back under the threshold, closes past it.
  const dragRef = useRef<{ startY: number; dy: number; raf: number } | null>(null)
  const sheetLike = variant !== 'alert'

  const onHandleTouchStart = (e: TouchEvent) => {
    dragRef.current = { startY: e.touches[0].clientY, dy: 0, raf: 0 }
  }
  const onHandleTouchMove = (e: TouchEvent) => {
    const drag = dragRef.current
    const panel = overlay.panelRef.current
    if (!drag || !panel) return
    drag.dy = Math.max(0, e.touches[0].clientY - drag.startY)
    if (!drag.raf) {
      drag.raf = requestAnimationFrame(() => {
        drag.raf = 0
        panel.style.transition = 'none'
        panel.style.transform = `translateY(${drag.dy}px)`
      })
    }
  }
  const onHandleTouchEnd = () => {
    const drag = dragRef.current
    const panel = overlay.panelRef.current
    dragRef.current = null
    if (!drag || !panel) return
    if (drag.raf) cancelAnimationFrame(drag.raf)
    if (drag.dy > 80) {
      panel.style.transition = ''
      panel.style.transform = ''
      overlay.requestClose('swipe')
    } else {
      panel.style.transition = 'transform 160ms cubic-bezier(0.32, 0.72, 0, 1)'
      panel.style.transform = ''
      window.setTimeout(() => {
        panel.style.transition = ''
      }, 180)
    }
  }

  if (overlay.refused) return null

  const side = variant === 'chat' || variant === 'drawer'

  return (
    <div
      data-testid={testId}
      className={cn(
        'fixed inset-0 flex bg-black/50 overscroll-contain motion-safe:animate-panel-fade',
        side && 'justify-end items-stretch max-sm:items-end',
        variant === 'modal' && 'items-center justify-center p-4 max-sm:items-end max-sm:p-0',
        variant === 'alert' && 'items-center justify-center p-4',
      )}
      // 60 base: above the floating theme toggle (z-50, later in the
      // DOM), which covered the chat Stop button at equal z (#466);
      // below the command palette (90) and toasts (100).
      style={{ zIndex: 60 + overlay.depth * 10 }}
      onClick={() => overlay.requestClose('backdrop')}
    >
      <div
        ref={overlay.panelRef}
        role={variant === 'alert' ? 'alertdialog' : 'dialog'}
        aria-modal="true"
        aria-label={ariaLabel ?? title}
        tabIndex={-1}
        data-testid={panelTestId}
        data-variant={variant}
        data-expanded={variant === 'chat' ? expanded : undefined}
        className={cn(
          'solid-panel flex flex-col min-h-0 overscroll-contain outline-none',
          side &&
            'w-full h-[92dvh] rounded-t-2xl rounded-b-none motion-safe:animate-panel-sheet ' +
              'sm:h-[100dvh] sm:rounded-t-none sm:rounded-b-none sm:rounded-r-none sm:rounded-l-2xl ' +
              'sm:motion-safe:animate-panel-side',
          variant === 'chat' &&
            'sm:w-[420px] sm:max-w-[100vw] sm:transition-[width] sm:duration-200 ' +
              'sm:ease-[cubic-bezier(0.32,0.72,0,1)] motion-reduce:transition-none',
          variant === 'chat' && expanded && 'sm:w-[720px]',
          variant === 'drawer' && 'sm:w-[480px] sm:max-w-[100vw]',
          variant === 'modal' &&
            'w-full max-h-[92dvh] rounded-t-2xl rounded-b-none motion-safe:animate-panel-sheet ' +
              'sm:max-h-[90dvh] sm:rounded-2xl sm:motion-safe:animate-panel-pop',
          variant === 'modal' && MODAL_WIDTH[size],
          variant === 'alert' &&
            'w-full max-w-[440px] max-h-[90dvh] motion-safe:animate-panel-pop',
          panelClassName,
        )}
        onClick={(e) => e.stopPropagation()}
      >
        {sheetLike && (
          <div
            aria-hidden="true"
            data-testid="panel-grab-handle"
            className="sm:hidden flex-none flex justify-center pt-2 pb-1 touch-none cursor-grab"
            onTouchStart={onHandleTouchStart}
            onTouchMove={onHandleTouchMove}
            onTouchEnd={onHandleTouchEnd}
            onTouchCancel={onHandleTouchEnd}
          >
            <span className="w-10 h-1 rounded-full bg-surface-600" />
          </div>
        )}

        <div className="flex-none flex items-start justify-between gap-3 px-5 pt-4 pb-3 border-b border-surface-700/30">
          <div className="min-w-0 flex-1">
            {header ?? (
              <>
                {title && <h2 className="text-lg font-semibold truncate">{title}</h2>}
                {subtitle && <p className="text-sm text-surface-500 mt-0.5">{subtitle}</p>}
              </>
            )}
          </div>
          <div className="flex items-center gap-1 flex-shrink-0">
            {headerActions}
            {variant === 'chat' && onToggleExpand && (
              <button
                type="button"
                onClick={onToggleExpand}
                className="icon-btn max-sm:hidden"
                aria-label={expanded ? 'Shrink chat panel' : 'Expand chat panel'}
                aria-pressed={expanded}
              >
                {expanded ? <MinimizeIcon size={16} /> : <MaximizeIcon size={16} />}
              </button>
            )}
            <button
              type="button"
              onClick={() => overlay.requestClose('close-button')}
              disabled={loading}
              className="icon-btn max-sm:w-11 max-sm:h-11 max-sm:min-w-11 max-sm:min-h-11"
              aria-label={closeLabel}
            >
              <XIcon size={16} />
            </button>
          </div>
        </div>

        <div
          data-testid="panel-body"
          className={cn(
            'flex-1 min-h-0 flex flex-col',
            scrollBody
              ? 'overflow-y-auto overscroll-contain touch-pan-y px-5 py-4'
              : 'overflow-hidden',
            bodyClassName,
          )}
        >
          {children}
        </div>

        {overlay.confirmingDiscard && (
          <div
            role="alert"
            className="flex-none flex flex-wrap items-center gap-2 px-5 py-3 border-t border-amber-500/30 bg-amber-500/10"
          >
            <p className="text-sm text-amber-200 flex-1 min-w-[10rem]">
              Discard unsaved changes?
            </p>
            <button
              ref={keepEditingRef}
              type="button"
              onClick={overlay.keepEditing}
              className="btn-secondary text-xs"
            >
              Keep editing
            </button>
            <button
              type="button"
              onClick={overlay.discardAndClose}
              className="btn-danger text-xs"
            >
              Discard
            </button>
          </div>
        )}

        {footer && (
          <div className="flex-none px-5 py-3 border-t border-surface-700/30 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
            {footer}
          </div>
        )}
      </div>
    </div>
  )
}
