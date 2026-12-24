import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangleIcon,
  CheckIcon,
  DownloadIcon,
  InfoIcon,
  RefreshCwIcon,
} from '@/components/Icons'
import UpdateBanner from '@/components/UpdateBanner'
import GithubLink from '@/components/GithubLink'
import { keys } from '@/api/keys'
import { fetchInstanceVersion, fetchUpdateCheck, type UpdateCheck } from '@/services/updateCheck'

/** Settings, About tab: version, update status, upgrade steps.
 *
 * The update check is admin-only on the backend, so a non-admin
 * lands on a plain explanation instead of an error. There is no
 * auto-update button on purpose: upgrading a self-hosted server app
 * is an operator action with a backup first, same as n8n, Dify,
 * Home Assistant and GitLab handle it. */

function UpgradeSteps() {
  return (
    <div className="glass-panel p-6 space-y-5">
      <div>
        <h2 className="text-lg font-semibold text-surface-100">How to upgrade</h2>
        <p className="text-sm text-surface-400 mt-1">
          AgentOS never updates itself. You run the upgrade, so you pick
          the moment and keep a way back.
        </p>
      </div>

      <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-surface-200">
        <p className="font-medium flex items-center gap-2">
          <AlertTriangleIcon size={16} className="text-amber-400 shrink-0" />
          Back up before you upgrade
        </p>
        <p className="text-surface-300 mt-1">
          Back up your database (or export your data) and keep a copy of
          your <code className="text-surface-100">ENCRYPTION_KEY</code> and
          other env secrets somewhere safe. Without the same encryption
          key, stored secrets cannot be read after a restore.
        </p>
      </div>

      <div className="space-y-4 text-sm">
        <div>
          <h3 className="font-medium text-surface-100">Docker Compose</h3>
          <pre className="mt-2 overflow-x-auto rounded-xl bg-surface-900/80 border border-surface-700/40 px-4 py-3 text-xs text-surface-200">{`docker compose pull
docker compose up -d`}</pre>
        </div>
        <div>
          <h3 className="font-medium text-surface-100">Heroku</h3>
          <p className="text-surface-400 mt-1">
            Push the new code the way you deployed the first time, for
            example <code className="text-surface-200">git push heroku main</code>,
            or trigger a deploy from the Heroku dashboard. Config vars,
            including <code className="text-surface-200">ENCRYPTION_KEY</code>,
            stay as they are.
          </p>
        </div>
        <div>
          <h3 className="font-medium text-surface-100">From source</h3>
          <pre className="mt-2 overflow-x-auto rounded-xl bg-surface-900/80 border border-surface-700/40 px-4 py-3 text-xs text-surface-200">{`git pull
# rebuild the frontend and restart the backend,
# the same way you built it the first time`}</pre>
        </div>
        <p className="text-surface-400">
          After upgrading, check the version here matches the release,
          then sign in and open a workspace to confirm your data is
          intact. Full detail, including turning the update check off
          for offline installs, is in docs/UPDATING.md in the repo.
        </p>
      </div>
    </div>
  )
}

function StatusPanel({ data }: { data: UpdateCheck }) {
  if (data.status === 'disabled') {
    return (
      <p className="text-sm text-surface-300 break-words">
        Update checks are turned off for this instance
        (<code className="text-surface-100 break-all">AGENTOS_UPDATE_CHECK_ENABLED=false</code>{' '}
        or <code className="text-surface-100 break-all">AGENTOS_OFFLINE_MODE=true</code>).
        No outbound request is made. Check the releases page manually
        when you want to upgrade.
      </p>
    )
  }
  if (data.check_failed) {
    return (
      <p className="text-sm text-surface-300">
        Could not check for updates. This instance may be offline, or
        GitHub may be unreachable. Nothing is broken: try again later,
        or check the releases page manually.
      </p>
    )
  }
  if (data.update_available) {
    return (
      <div className="space-y-3">
        <p className="text-sm text-surface-200 flex flex-wrap items-center gap-2">
          <DownloadIcon size={16} className="text-primary-400" />
          <span>
            Update available: <strong>v{data.latest_version}</strong>
            {data.published_at && (
              <span className="text-surface-400">
                {' '}published {new Date(data.published_at).toLocaleDateString()}
              </span>
            )}
          </span>
          {data.security && (
            <span className="rounded-full border border-red-500/40 bg-red-500/15 px-2 py-0.5 text-xs font-medium text-red-300">
              Security release, upgrade soon
            </span>
          )}
        </p>
        {data.changelog_excerpt && (
          <p className="text-sm text-surface-400 break-words">{data.changelog_excerpt}</p>
        )}
        <p className="text-sm">
          <a
            href={data.release_url}
            target="_blank"
            rel="noreferrer"
            className="text-primary-400 hover:underline break-words"
          >
            Read the full release notes and changelog
          </a>
        </p>
      </div>
    )
  }
  return (
    <p className="text-sm text-surface-300 flex items-center gap-2">
      <CheckIcon size={16} className="text-emerald-400" />
      You are up to date. v{data.current_version} is the latest release.
    </p>
  )
}

export default function AboutTab() {
  const queryClient = useQueryClient()
  // The version is public (#432): read it from /health so a
  // non-admin sees which version this instance runs even though
  // the update check below stays admin only.
  const { data: healthVersion } = useQuery({
    queryKey: keys.instanceVersion,
    queryFn: () => fetchInstanceVersion(),
    staleTime: 5 * 60_000,
    retry: false,
  })
  const { data, isLoading, isError, error, isFetching } = useQuery({
    queryKey: keys.updateCheck,
    queryFn: () => fetchUpdateCheck(),
    staleTime: 60 * 60_000,
    retry: false,
  })

  const status = (error as { response?: { status?: number } } | null)?.response?.status
  const forbidden = isError && status === 403

  async function checkAgain() {
    const fresh = await fetchUpdateCheck(true)
    queryClient.setQueryData(keys.updateCheck, fresh)
  }

  return (
    <div className="space-y-8">
      <UpdateBanner />

      <div className="glass-panel p-6 space-y-5">
        <div className="flex flex-wrap items-center gap-3 pb-4 border-b border-surface-700/30">
          <div className="w-10 h-10 rounded-xl bg-primary-500/10 border border-primary-500/20 flex items-center justify-center">
            <InfoIcon size={20} className="text-primary-400" />
          </div>
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold text-surface-100">About AgentOS</h2>
            <p className="text-xs text-surface-500">
              Version and update status for this instance
            </p>
          </div>
          <GithubLink label className="ml-auto" />
          {!forbidden && (
            <button
              type="button"
              onClick={checkAgain}
              disabled={isFetching}
              className="btn-secondary inline-flex items-center gap-2 text-sm disabled:opacity-50"
            >
              <RefreshCwIcon size={14} />
              Check again
            </button>
          )}
        </div>

        {healthVersion && (
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
            <div>
              <dt className="text-surface-500">Current version</dt>
              <dd className="text-surface-100 font-medium mt-0.5">v{healthVersion}</dd>
            </div>
          </dl>
        )}

        {isLoading ? (
          <p className="text-sm text-surface-400">Checking for updates…</p>
        ) : forbidden ? (
          <p className="text-sm text-surface-300">
            Update checks are admin only. Ask the person who runs this
            instance about upgrades. If that is you, sign in with the
            admin account.
          </p>
        ) : isError || !data ? (
          <p className="text-sm text-surface-300">
            Could not check for updates right now. Try again in a bit.
          </p>
        ) : (
          <>
            <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
              {!healthVersion && (
                <div>
                  <dt className="text-surface-500">Current version</dt>
                  <dd className="text-surface-100 font-medium mt-0.5">
                    v{data.current_version}
                  </dd>
                </div>
              )}
              <div>
                <dt className="text-surface-500">Latest release</dt>
                <dd className="text-surface-100 font-medium mt-0.5">
                  {data.latest_version ? `v${data.latest_version}` : 'Not checked'}
                </dd>
              </div>
            </dl>
            <StatusPanel data={data} />
            <p className="text-xs text-surface-500 break-words">
              The check asks GitHub for the latest public release and
              sends no user data or telemetry. Results are cached for
              6 hours{data.cached ? ' (this one is cached)' : ''}. Last
              checked {new Date(data.checked_at).toLocaleString()}.
            </p>
          </>
        )}
      </div>

      <UpgradeSteps />
    </div>
  )
}
