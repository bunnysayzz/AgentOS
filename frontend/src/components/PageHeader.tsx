import { type ReactNode } from 'react'
import WorkspaceSelector from '@/components/WorkspaceSelector'

interface PageHeaderProps {
  title: string
  subtitle?: string
  icon?: ReactNode
  actions?: ReactNode
  right?: ReactNode
  /** Render the workspace picker in the action row (workspace-scoped pages). */
  workspacePicker?: boolean
}

/**
 * Standard page header - every content page uses the same title / subtitle /
 * action row so the app feels like one product instead of a patchwork.
 */
export default function PageHeader({ title, subtitle, icon, actions, right, workspacePicker }: PageHeaderProps) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="flex items-center gap-3 min-w-0">
        {icon && (
          <div className="w-10 h-10 rounded-2xl bg-surface-800 border border-surface-700/50 flex items-center justify-center flex-shrink-0">
            {icon}
          </div>
        )}
        <div className="min-w-0">
          <h1 className="text-2xl sm:text-[32px] leading-tight font-extrabold tracking-[-0.02em] text-surface-100 break-words">{title}</h1>
          {subtitle && <p className="text-surface-500 text-sm mt-0.5 break-words">{subtitle}</p>}
        </div>
      </div>
      {/* The actions row must shrink with the container (min-w-0) so its
          children wrap instead of pushing the page sideways: with
          flex-shrink-0 the row kept its natural width and the "New Prompt"
          button ended 18px past the right edge at 360px. */}
      <div className="flex items-center gap-2 flex-wrap min-w-0 w-full sm:w-auto">
        {workspacePicker && <WorkspaceSelector />}
        {actions}
        {right}
      </div>
    </div>
  )
}