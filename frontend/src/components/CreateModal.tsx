import type { ReactNode } from 'react'
import Panel from '@/components/Panel'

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
  /** Unsaved form state: Escape/backdrop/close ask before discarding. */
  isDirty?: boolean
  /** Submit in flight: close paths refuse until it settles. */
  loading?: boolean
}

/**
 * Create/edit dialog on the shared Panel shell (modal variant):
 * sticky header and footer with only the body scrolling, focus trap
 * with return to the trigger, body scroll lock, bottom sheet on
 * phone, dirty and loading guards. Callers keep the same props.
 */
export default function CreateModal({
  title,
  subtitle,
  onClose,
  children,
  footer,
  wide,
  testId,
  isDirty,
  loading,
}: CreateModalProps) {
  return (
    <Panel
      variant="modal"
      size={wide ? 'lg' : 'md'}
      title={title}
      subtitle={subtitle}
      onClose={onClose}
      testId={testId}
      isDirty={isDirty}
      loading={loading}
      footer={
        footer ? (
          <div className="flex flex-wrap items-center justify-end gap-2">{footer}</div>
        ) : undefined
      }
    >
      <div className="space-y-4">{children}</div>
    </Panel>
  )
}
