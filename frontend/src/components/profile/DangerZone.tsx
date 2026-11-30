import { AlertTriangleIcon, DownloadIcon, TrashIcon } from '@/components/Icons'

interface DangerZoneProps {
  accountId?: string
  exporting: boolean
  deleting: boolean
  onExport: () => void
  onDelete: () => void
}

/** Danger Zone - GDPR: export your data or delete your account. */
export default function DangerZone({ accountId, exporting, deleting, onExport, onDelete }: DangerZoneProps) {
  return (
    <div className="space-y-5">
      <div className="glass-panel p-4">
        <div className="flex items-center justify-between text-sm">
          <span className="text-surface-500">Account ID</span>
          <span className="text-surface-300 font-mono text-xs">{accountId}</span>
        </div>
      </div>

      <div className="glass-panel p-6 space-y-5 border-red-500/20">
        <div className="flex items-center gap-3 pb-4 border-b border-surface-700/30">
          <div className="w-10 h-10 rounded-xl bg-red-500/10 border border-red-500/20 flex items-center justify-center">
            <AlertTriangleIcon size={20} className="text-red-400" />
          </div>
          <div>
            <h2 className="text-lg font-semibold text-surface-100">Danger Zone</h2>
            <p className="text-xs text-surface-500">Data portability & account deletion (GDPR/CCPA)</p>
          </div>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl bg-surface-900/50 border border-surface-800 p-4">
          <div>
            <p className="text-sm font-medium text-surface-200">Export your data</p>
            <p className="text-xs text-surface-500 mt-0.5">
              Download a JSON snapshot of your workspaces, agents, workflows, prompts, secrets, and more.
            </p>
          </div>
          <button
            onClick={onExport}
            disabled={exporting}
            className="btn-secondary flex items-center gap-2 text-xs px-4 py-2 flex-shrink-0"
          >
            <DownloadIcon size={14} />
            {exporting ? 'Preparing…' : 'Export data'}
          </button>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl bg-red-500/5 border border-red-500/20 p-4">
          <div>
            <p className="text-sm font-medium text-red-300">Delete account</p>
            <p className="text-xs text-surface-500 mt-0.5">
              Permanently deletes your profile, workspaces you own, and everything in them. This cannot be undone.
            </p>
          </div>
          <button
            onClick={onDelete}
            disabled={deleting}
            className="px-4 py-2 rounded-lg bg-red-500/10 hover:bg-red-500/20 border border-red-500/30 text-red-400 hover:text-red-300 text-xs font-semibold transition-colors flex items-center gap-2 flex-shrink-0 disabled:opacity-50"
          >
            <TrashIcon size={14} />
            {deleting ? 'Deleting…' : 'Delete account'}
          </button>
        </div>
      </div>
    </div>
  )
}
