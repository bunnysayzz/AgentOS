import { Link } from 'react-router-dom'
import WorkspaceSelector from '@/components/WorkspaceSelector'
import { LayersIcon, PlusIcon } from '@/components/Icons'

interface WorkspaceRequiredProps {
  title: string
  description?: string
  /** The workspace list is still loading: show a loading card instead
   * of the gate, so a slow list never reads as "no workspace". */
  loading?: boolean
}

/**
 * Polished fallback for workspace-scoped pages when no workspace is selected:
 * a centered glass card with the workspace dropdown front and center, instead
 * of a bare heading + dropdown pair.
 */
export default function WorkspaceRequired({ title, description, loading }: WorkspaceRequiredProps) {
  if (loading) {
    return (
      <div className="min-h-[50vh] flex items-center justify-center">
        <div className="glass-panel p-10 sm:p-12 text-center max-w-md w-full">
          <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-gradient-to-br from-surface-800 to-surface-900 border border-surface-700/50 flex items-center justify-center">
            <div className="w-6 h-6 border-2 border-white/30 border-t-white rounded-full animate-spin" />
          </div>
          <h1 className="text-xl font-bold text-surface-100">{title}</h1>
          <p className="text-sm text-surface-400 mt-1 mb-6">Loading workspaces…</p>
        </div>
      </div>
    )
  }
  return (
    <div className="min-h-[50vh] flex items-center justify-center">
      <div className="glass-panel p-10 sm:p-12 text-center max-w-md w-full">
        <div className="w-16 h-16 mx-auto mb-4 rounded-2xl bg-gradient-to-br from-surface-800 to-surface-900 border border-surface-700/50 flex items-center justify-center">
          <LayersIcon size={26} className="text-surface-500" />
        </div>
        <h1 className="text-xl font-bold text-surface-100">{title}</h1>
        <p className="text-sm text-surface-400 mt-1 mb-6">
          {description || 'Pick a workspace to get started.'}
        </p>
        <div className="flex flex-col items-center gap-3">
          <WorkspaceSelector />
          <Link to="/workspaces" className="btn-primary flex items-center gap-2">
            <PlusIcon size={16} />
            Create workspace
          </Link>
        </div>
      </div>
    </div>
  )
}