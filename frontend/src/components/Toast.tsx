import { useEffect, useCallback } from 'react'
import { motion, AnimatePresence } from 'framer-motion'
import { useToastStore, type Toast, type ToastType } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { CheckCircleIcon, XCircleIcon, AlertCircleIcon, InfoIcon, XIcon } from '@/components/Icons'

const iconMap: Record<ToastType, React.FC<{ size?: number; className?: string }>> = {
  success: CheckCircleIcon,
  error: XCircleIcon,
  warning: AlertCircleIcon,
  info: InfoIcon,
}

const colorMap: Record<ToastType, string> = {
  // Solid base: the old 10% tint + backdrop-blur let page content show
  // through the toast in dark mode. bg-surface-900 is opaque in both
  // themes; the type color stays on the border and text.
  success: 'border-emerald-500/30 bg-surface-900 text-emerald-400',
  error: 'border-red-500/30 bg-surface-900 text-red-400',
  warning: 'border-amber-500/30 bg-surface-900 text-amber-400',
  info: 'border-blue-500/30 bg-surface-900 text-blue-400',
}

const iconColorMap: Record<ToastType, string> = {
  success: 'text-emerald-400',
  error: 'text-red-400',
  warning: 'text-amber-400',
  info: 'text-blue-400',
}

function ToastItem({ toast: t, onRemove }: { toast: Toast; onRemove: (id: string) => void }) {
  const Icon = iconMap[t.type]

  useEffect(() => {
    if (t.duration && t.duration > 0) {
      const timer = setTimeout(() => onRemove(t.id), t.duration)
      return () => clearTimeout(timer)
    }
  }, [t.id, t.duration, onRemove])

  return (
    <motion.div
      layout
      initial={{ opacity: 0, x: 50, scale: 0.95 }}
      animate={{ opacity: 1, x: 0, scale: 1 }}
      exit={{ opacity: 0, x: 50, scale: 0.95, transition: { duration: 0.2 } }}
      transition={{ type: "spring", stiffness: 400, damping: 30 }}
      className={cn(
        'flex items-start gap-3 px-4 py-3 rounded-xl border shadow-xl',
        colorMap[t.type],
      )}
    >
      <motion.div
        initial={{ scale: 0 }}
        animate={{ scale: 1 }}
        transition={{ delay: 0.1, type: "spring", stiffness: 500, damping: 25 }}
      >
        <Icon size={18} className={cn('flex-shrink-0 mt-0.5', iconColorMap[t.type])} />
      </motion.div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-semibold">{t.title}</p>
        {t.message && <p className="text-xs mt-0.5">{t.message}</p>}
        {t.action && (
          <button
            type="button"
            onClick={() => { void t.action?.onClick(); onRemove(t.id) }}
            className="mt-2 px-3 py-1 rounded-full text-xs font-semibold border border-current hover:bg-surface-800 transition-colors"
          >
            {t.action.label}
          </button>
        )}
      </div>
      <motion.button
        onClick={() => onRemove(t.id)}
        aria-label="Dismiss notification"
        className="flex-shrink-0 p-1.5 min-w-8 min-h-8 rounded-md hover:bg-surface-800 transition-colors"
        whileHover={{ scale: 1.1 }}
        whileTap={{ scale: 0.9 }}
      >
        <XIcon size={14} />
      </motion.button>
    </motion.div>
  )
}

export default function ToastContainer() {
  const toasts = useToastStore((s) => s.toasts)
  const removeToast = useToastStore((s) => s.removeToast)
  const onRemove = useCallback((id: string) => removeToast(id), [removeToast])

  if (toasts.length === 0) return null

  return (
    <div role="status" aria-live="polite" className="fixed top-4 right-4 z-[100] flex flex-col gap-2 max-w-sm w-[calc(100vw-2rem)] sm:w-full pointer-events-none">
      <AnimatePresence mode="popLayout">
        {toasts.map((t) => (
          <div key={t.id} className="pointer-events-auto">
            <ToastItem toast={t} onRemove={onRemove} />
          </div>
        ))}
      </AnimatePresence>
    </div>
  )
}
