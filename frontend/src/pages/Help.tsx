import { useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import PageHeader from '@/components/PageHeader'
import { CopyIcon, ExternalLinkIcon, InfoIcon } from '@/components/Icons'
import { toast } from '@/stores/toastStore'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { keys } from '@/api/keys'
import {
  GITHUB_ISSUES_URL,
  GITHUB_SECURITY_URL,
  buildBugReportBody,
  buildBugReportUrl,
  safePagePath,
} from '@/utils/bugReport'

export default function Help() {
  const location = useLocation()
  const wsId = useWorkspaceId()
  const { role } = useWorkspaceRole(wsId)
  const isGuest = useIsGuest()
  const [description, setDescription] = useState('')
  // The page the user came from is the useful one. Help itself is
  // where they landed, so the referrer path is kept in state on first
  // render when the router carried one.
  const [fromPage] = useState<string>(() => {
    const from = (location.state as { from?: string } | null)?.from
    return safePagePath(typeof from === 'string' && from ? from : location.pathname)
  })

  const { data: version } = useQuery({
    queryKey: keys.instanceVersion,
    queryFn: () =>
      api.get<{ version?: string }>('/').then((r) => r.data.version ?? 'unknown'),
    staleTime: 5 * 60_000,
    retry: 1,
  })

  const ctx = {
    version: version ? `v${version}` : 'unknown',
    page: fromPage,
    browser: typeof navigator !== 'undefined' ? navigator.userAgent : 'unknown',
    role: isGuest ? 'guest, read-only demo' : role ?? 'signed in, no workspace role loaded',
  }
  const body = buildBugReportBody(ctx, description)

  async function copyReport() {
    try {
      await navigator.clipboard.writeText(body)
      toast.success('Copied', 'The bug report text is on your clipboard.')
    } catch {
      toast.error('Could not copy', 'Select the preview text and copy it by hand.')
    }
  }

  return (
    <div className="space-y-6 max-w-3xl">
      <PageHeader title="Help" subtitle="Support, version and bug reports" />

      <div className="glass-panel p-6 space-y-4">
        <h2 className="text-lg font-semibold text-surface-100 flex items-center gap-2">
          <InfoIcon size={18} className="text-primary-400" /> This instance
        </h2>
        <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 text-sm">
          <div>
            <dt className="text-surface-500">Version</dt>
            <dd className="text-surface-100 font-medium mt-0.5">{ctx.version}</dd>
          </div>
          <div>
            <dt className="text-surface-500">Your workspace role</dt>
            <dd className="text-surface-100 font-medium mt-0.5 break-words">{ctx.role}</dd>
          </div>
        </dl>
        <p className="text-sm text-surface-400">
          {isGuest ? (
            <>
              You are browsing the read-only demo.{' '}
              <Link to="/login?next=/help&reason=Settings+need+an+account" className="text-primary-400 hover:underline">
                Sign in
              </Link>{' '}
              to create your own workspace and change settings.
            </>
          ) : (
            <>
              Update status lives in{' '}
              <Link to="/settings?tab=about" className="text-primary-400 hover:underline">
                Settings, About
              </Link>
              .
            </>
          )}{' '}
          There is no support email for this project. Bugs and questions go
          to GitHub issues, security problems go through the private security
          form. If someone else runs this instance for you, they are your
          first contact for account and data questions.
        </p>
        <div className="flex flex-wrap gap-2">
          <a
            href={GITHUB_ISSUES_URL}
            target="_blank"
            rel="noreferrer"
            className="btn-secondary inline-flex items-center gap-2"
          >
            GitHub issues <ExternalLinkIcon size={14} />
          </a>
          <a
            href={GITHUB_SECURITY_URL}
            target="_blank"
            rel="noreferrer"
            className="btn-secondary inline-flex items-center gap-2"
          >
            Report a security issue privately <ExternalLinkIcon size={14} />
          </a>
          <Link to="/privacy" className="btn-secondary inline-flex items-center gap-2">
            Privacy policy
          </Link>
          <Link to="/terms" className="btn-secondary inline-flex items-center gap-2">
            Terms
          </Link>
        </div>
      </div>

      <div className="glass-panel p-6 space-y-4">
        <h2 className="text-lg font-semibold text-surface-100">Report a bug</h2>
        <p className="text-sm text-surface-400">
          Write what happened. The report carries only the version, the page
          path, your browser and your workspace role. No email, no workspace
          name, no keys, no tokens. Check the preview, then open the GitHub
          issue or copy the text. Nothing is sent until you submit it there.
          Do not paste secrets or private data into the description.
        </p>
        <div>
          <label htmlFor="bug-description" className="text-sm font-medium text-surface-200">
            What happened?
          </label>
          <textarea
            id="bug-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={5}
            className="input-field mt-2"
            placeholder="What you did, what you expected, what happened instead."
          />
        </div>
        <div>
          <p className="text-sm font-medium text-surface-200">Preview, exactly as filed</p>
          <pre className="mt-2 overflow-x-auto rounded-xl bg-surface-900/80 border border-surface-700/40 px-4 py-3 text-xs text-surface-200 whitespace-pre-wrap break-words">
            {body}
          </pre>
        </div>
        <div className="flex flex-wrap gap-2">
          <a
            href={buildBugReportUrl(ctx, description)}
            target="_blank"
            rel="noreferrer"
            className="btn-primary inline-flex items-center gap-2"
          >
            Open GitHub issue <ExternalLinkIcon size={14} />
          </a>
          <button
            type="button"
            onClick={copyReport}
            className="btn-secondary inline-flex items-center gap-2"
          >
            <CopyIcon size={14} /> Copy report
          </button>
        </div>
      </div>
    </div>
  )
}
