import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { AlertTriangleIcon, DownloadIcon, XIcon } from '@/components/Icons'
import { useAuthStore } from '@/stores/authStore'
import { keys } from '@/api/keys'
import {
  dismissUpdate,
  fetchUpdateCheck,
  isUpdateDismissed,
} from '@/services/updateCheck'

/** Small admin-only banner when a newer release exists.
 *
 * Superusers only: on a shared hosted instance a workspace owner is
 * not the operator, and upgrade notices are operator business. The
 * query stays disabled for everyone else, so no request is made.
 * Dismissal is per version in localStorage. Security releases get
 * the urgent treatment. This never updates anything: it links to
 * Settings > About, which has the manual upgrade steps. */
export default function UpdateBanner() {
  const user = useAuthStore((s) => s.user)
  const isSuperuser = !!user?.isSuperuser
  const [dismissedVersion, setDismissedVersion] = useState<string | null>(null)

  const { data } = useQuery({
    queryKey: keys.updateCheck,
    queryFn: () => fetchUpdateCheck(),
    enabled: isSuperuser,
    staleTime: 60 * 60_000,
    retry: false,
  })

  if (!isSuperuser || !data?.update_available || !data.latest_version) return null
  if (dismissedVersion === data.latest_version) return null
  if (isUpdateDismissed(data.latest_version)) return null

  const security = data.security
  return (
    <div
      role={security ? 'alert' : 'status'}
      className={
        security
          ? 'flex items-start gap-3 rounded-2xl border border-red-500/40 bg-red-500/10 px-4 py-3'
          : 'flex items-start gap-3 rounded-2xl border border-primary-500/30 bg-primary-500/10 px-4 py-3'
      }
    >
      {security ? (
        <AlertTriangleIcon size={18} className="text-red-400 mt-0.5 shrink-0" />
      ) : (
        <DownloadIcon size={18} className="text-primary-400 mt-0.5 shrink-0" />
      )}
      <div className="min-w-0 flex-1 text-sm">
        <p className="font-medium text-surface-100">
          {security
            ? `Security update available: AgentOS v${data.latest_version}`
            : `Update available: AgentOS v${data.latest_version}`}
          <span className="text-surface-400 font-normal">
            {' '}(you are on v{data.current_version})
          </span>
        </p>
        <p className="text-surface-400 mt-0.5">
          {security
            ? 'This release fixes a security issue. Back up first, then upgrade soon.'
            : 'Back up first, then upgrade when it suits you.'}{' '}
          <Link to="/settings?tab=about" className="text-primary-400 hover:underline">
            See upgrade steps
          </Link>
          {data.release_url && (
            <>
              {' · '}
              <a
                href={data.release_url}
                target="_blank"
                rel="noreferrer"
                className="text-primary-400 hover:underline"
              >
                Release notes
              </a>
            </>
          )}
        </p>
      </div>
      <button
        type="button"
        aria-label={`Dismiss update notice for v${data.latest_version}`}
        className="shrink-0 rounded-lg p-1 text-surface-400 hover:text-surface-100"
        onClick={() => {
          dismissUpdate(data.latest_version!)
          setDismissedVersion(data.latest_version)
        }}
      >
        <XIcon size={16} />
      </button>
    </div>
  )
}
