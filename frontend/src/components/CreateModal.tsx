import { useEffect, type ReactNode } from 'react'
import { XIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'

interface CreateModalProps {
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
  /** Footer action row (Cancel / Create buttons live in the caller). */
  footer?: ReactNode
  /** Wider panel for forms with pickers / templates. */
  wide?: boolean
  testId?: string
}

/**
 * The app's single modal shell - overlay, Escape-to-close, click-outside
 * to dismiss, panel, title row. Every create/edit dialog renders this
 * instead of its own `fixed inset-0 z-50 …` copy.
 */
export default function CreateModal({ title, subtitle, onClose, children, footer, wide, testId }: CreateModalProps) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div
      data-testid={testId}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div
        className={cn('w-full solid-panel p-6 max-h-[90vh] overflow-y-auto', wide ? 'max-w-lg' : 'max-w-md')}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-3 mb-4">
          <div className="min-w-0">
            <h2 className="text-lg font-semibold">{title}</h2>
            {subtitle && <p className="text-sm text-surface-500 mt-0.5">{subtitle}</p>}
          </div>
          <button
            onClick={onClose}
            className="p-1.5 rounded-lg text-surface-500 hover:text-surface-200 hover:bg-surface-800 transition-all flex-shrink-0"
            aria-label="Close"
          >
            <XIcon size={16} />
          </button>
        </div>
        <div className="space-y-4">{children}</div>
        {footer && <div className="flex flex-wrap items-center justify-end gap-2 pt-4">{footer}</div>}
      </div>
    </div>
  )
}
