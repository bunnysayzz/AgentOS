import { useCallback, useEffect, useState } from 'react'
import { useConfirmStore } from '@/stores/confirmStore'
import Panel from '@/components/Panel'
import { cn } from '@/utils/cn'
import { AlertTriangleIcon } from '@/components/Icons'

const variantStyles = {
  danger: {
    icon: 'text-red-400',
    border: 'border-red-500/30',
    button: 'btn-danger',
  },
  warning: {
    icon: 'text-amber-400',
    border: 'border-amber-500/30',
    button: 'btn-danger bg-amber-600 hover:bg-amber-500',
  },
  info: {
    icon: 'text-blue-400',
    border: 'border-blue-500/30',
    button: 'btn-primary',
  },
}

/**
 * Destructive-decision dialog on the shared Panel shell (alert
 * variant): backdrop clicks never dismiss it, focus lands on the
 * safe action, Escape cancels, focus traps and returns to the
 * trigger, and while the action runs every close path is locked.
 * Irreversible actions can demand a typed phrase first.
 */
export default function ConfirmDialog() {
  const { options, isOpen, loading, close } = useConfirmStore()
  const [typed, setTyped] = useState('')

  useEffect(() => {
    if (isOpen) setTyped('')
  }, [isOpen, options])

  const handleConfirm = useCallback(async () => {
    if (!options) return
    useConfirmStore.setState({ loading: true })
    try {
      await options.onConfirm()
    } finally {
      close()
    }
  }, [options, close])

  const handleCancel = useCallback(() => {
    options?.onCancel?.()
    close()
  }, [options, close])

  if (!options || !isOpen) return null

  const styles = variantStyles[options.variant || 'danger']
  const phraseOk = !options.confirmPhrase || typed.trim() === options.confirmPhrase

  return (
    <Panel
      variant="alert"
      onClose={handleCancel}
      loading={loading}
      ariaLabel={options.title}
      closeLabel="Close dialog"
      bodyClassName={options.confirmPhrase ? undefined : 'hidden'}
      header={
        <div className="flex items-start gap-4">
          <div
            className={cn(
              'w-10 h-10 rounded-xl flex items-center justify-center flex-shrink-0',
              'bg-surface-800 border',
              styles.border,
            )}
          >
            <AlertTriangleIcon size={20} className={styles.icon} />
          </div>
          <div className="flex-1 min-w-0">
            <h3 className="text-lg font-semibold text-surface-100">{options.title}</h3>
            <p className="mt-1 text-sm text-surface-400">{options.message}</p>
          </div>
        </div>
      }
      footer={
        <div className="flex items-center gap-3 justify-end">
          <button
            type="button"
            data-safe-action
            onClick={handleCancel}
            disabled={loading}
            className="btn-secondary"
          >
            {options.cancelText || 'Cancel'}
          </button>
          <button
            type="button"
            onClick={handleConfirm}
            disabled={loading || !phraseOk}
            className={styles.button}
          >
            {loading ? (
              <span className="flex items-center gap-2">
                <span className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                Processing...
              </span>
            ) : (
              options.confirmText || 'Confirm'
            )}
          </button>
        </div>
      }
    >
      {options.confirmPhrase && (
        <label className="block">
          <span className="text-sm text-surface-400">
            Type <span className="font-semibold text-surface-200">{options.confirmPhrase}</span>{' '}
            to confirm. This cannot be undone.
          </span>
          <input
            type="text"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            disabled={loading}
            autoComplete="off"
            aria-label={`Type ${options.confirmPhrase} to confirm`}
            className="input-field mt-2"
          />
        </label>
      )}
    </Panel>
  )
}
