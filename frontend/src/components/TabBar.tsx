import { useEffect, useId, useRef } from 'react'
import { motion } from 'framer-motion'
import { cn } from '@/utils/cn'

export interface TabItem<T extends string> {
  id: T
  label: string
  icon?: React.FC<{ size?: number; className?: string }>
}

interface TabBarProps<T extends string> {
  tabs: TabItem<T>[]
  active: T
  onChange: (id: T) => void
  className?: string
  ariaLabel?: string
}

/**
 * The app's single tab treatment, used by every tabbed surface
 * (Settings, Telemetry, Agents, Tools, Workflows, MCP, API key
 * guide). Pattern copied from the shadcn/ui animated Tabs family
 * (Radix Tabs semantics + a Motion shared-layout pill, as in Arc UI's
 * Tabs and Ballmac UI's Animated Tabs): one shared pill glides between
 * tabs on a spring instead of jumping, the bar spans the full width
 * with tabs sharing the space evenly, labels stay centered, and on a
 * narrow screen the strip scrolls horizontally with the active tab
 * kept in view instead of wrapping or cutting anything off.
 * Keyboard: ArrowLeft/ArrowRight move between tabs, Home/End jump to
 * the ends (Radix roving-focus behaviour, activation follows focus).
 */
export default function TabBar<T extends string>({ tabs, active, onChange, className, ariaLabel }: TabBarProps<T>) {
  // Unique per instance so pills never animate across sibling bars.
  const pillId = useId()
  const listRef = useRef<HTMLDivElement>(null)
  const buttonRefs = useRef<(HTMLButtonElement | null)[]>([])
  const firstRender = useRef(true)

  // Keep the active tab visible when it changes (and on mount, when the
  // bar loads mid-scroll on a phone). Instant under reduced motion.
  // #436: depend on the tab-id signature, not the tabs array identity
  // (callers rebuild it every render, which re-ran a smooth
  // scrollIntoView on every render), and scroll only this strip:
  // scrollIntoView also scrolls the page, and the gliding strip plus
  // the springing pill read as highlight/content disagreement.
  const tabSignature = tabs.map((t) => t.id).join('|')
  const reducedMotion =
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  useEffect(() => {
    const list = listRef.current
    const el = buttonRefs.current[tabs.findIndex((t) => t.id === active)]
    if (!list || !el) return
    // Rect-based, not offsetLeft: offsetLeft is measured from the
    // offsetParent, so on a page with a 240px sidebar it includes that
    // margin and the strip scrolled on mount, pushing the first tab
    // under the sidebar at 768px (#546, main e2e red).
    const elRect = el.getBoundingClientRect()
    const listRect = list.getBoundingClientRect()
    const elCenterInStrip =
      list.scrollLeft + (elRect.left - listRect.left) + elRect.width / 2
    const maxScroll = Math.max(0, list.scrollWidth - list.clientWidth)
    const target = Math.min(
      maxScroll,
      Math.max(0, elCenterInStrip - list.clientWidth / 2),
    )
    if (Math.abs(list.scrollLeft - target) > 1) {
      list.scrollTo({
        left: target,
        behavior: firstRender.current || reducedMotion ? 'auto' : 'smooth',
      })
    }
    firstRender.current = false
    // tabSignature stands in for tabs identity on purpose (#436).
  }, [active, tabSignature])

  const focusTab = (index: number) => {
    const next = (index + tabs.length) % tabs.length
    buttonRefs.current[next]?.focus()
    onChange(tabs[next].id)
  }

  const onKeyDown = (e: React.KeyboardEvent) => {
    const index = tabs.findIndex((t) => t.id === active)
    if (e.key === 'ArrowRight') {
      e.preventDefault()
      focusTab(index + 1)
    } else if (e.key === 'ArrowLeft') {
      e.preventDefault()
      focusTab(index - 1)
    } else if (e.key === 'Home') {
      e.preventDefault()
      focusTab(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      focusTab(tabs.length - 1)
    }
  }

  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
      className={cn(
        'no-scrollbar flex w-fit max-w-full gap-1 overflow-x-auto scroll-px-1 p-1 rounded-xl bg-surface-800/40 border border-surface-700/20',
        className,
      )}
    >
      {tabs.map((t, i) => {
        const isActive = t.id === active
        const Icon = t.icon
        return (
          <button
            key={t.id}
            ref={(el) => {
              buttonRefs.current[i] = el
            }}
            role="tab"
            aria-selected={isActive}
            tabIndex={isActive ? 0 : -1}
            onClick={() => onChange(t.id)}
            className={cn(
              'relative isolate inline-flex h-9 min-w-max flex-none items-center justify-center gap-1.5 overflow-hidden whitespace-nowrap rounded-lg px-3 text-[13px] font-medium leading-none transition-colors duration-150',
              // Dark text on the yellow pill (#458): white on
              // primary-500/600 is under 2.5:1 in both themes.
              isActive ? 'text-[#111111]' : 'text-surface-400 hover:text-surface-200',
            )}
          >
            {isActive && (
              <motion.span
                layoutId={pillId}
                className="pointer-events-none absolute inset-0 rounded-lg bg-gradient-to-b from-primary-500/90 to-primary-600/80 shadow-sm shadow-primary-500/25"
                transition={reducedMotion ? { duration: 0 } : { type: 'spring', stiffness: 700, damping: 56 }}
              />
            )}
            {/* Icon and label are siblings in one inline flex row.
                Nesting the block-level svg inside the truncating label
                span stacked a huge icon above the text (Settings
                screenshot bug); the fixed 16px box can never grow. */}
            {Icon && (
              <span aria-hidden="true" className="relative z-10 flex h-4 w-4 flex-none items-center justify-center [&>svg]:block [&>svg]:h-4 [&>svg]:w-4">
                <Icon size={16} className="h-4 w-4 flex-none" />
              </span>
            )}
            <span className="relative z-10 min-w-0 truncate leading-none">{t.label}</span>
          </button>
        )
      })}
    </div>
  )
}
