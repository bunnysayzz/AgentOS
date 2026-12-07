import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { apiErrorStatus } from '@/utils/apiError'
import { useAuthStore } from '@/stores/authStore'
import { useIsGuest } from '@/utils/guest'
import { toast } from '@/stores/toastStore'
import { CheckIcon, MailIcon, UsersIcon, XIcon } from '@/components/Icons'
import { keys } from '@/api/keys'

interface InvitePreview {
  id: string
  workspace_id: string
  workspace_name?: string | null
  email: string
  role: string
  invited_by_name?: string | null
  expires_at?: string | null
  created_at: string
}

export default function InviteAccept() {
  const { token } = useParams<{ token: string }>()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const userEmail = useAuthStore((s) => s.user?.email)
  const isAuthenticated = useAuthStore((s) => s.isAuthenticated)
  const isGuest = useIsGuest()
  const [joined, setJoined] = useState(false)
  const [declined, setDeclined] = useState(false)

  const { data: invite, isLoading, error } = useQuery({
    queryKey: keys.invitePreview(token),
    queryFn: () => api.get<InvitePreview>(`/invites/${token}`).then((r) => r.data),
    enabled: !!token && isAuthenticated && !isGuest,
    retry: false,
  })

  const { mutate: accept, isPending: accepting } = useMutation({
    mutationFn: () => api.post(`/invites/${token}/accept`).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.myInvites })
      qc.invalidateQueries({ queryKey: keys.workspaces })
      setJoined(true)
      toast.success('Welcome to the workspace', 'You are now a member.')
    },
    onError: (err: unknown) => toast.error('Could not accept', apiErrorMessage(err, 'Could not accept the invite.')),
  })

  const { mutate: decline, isPending: declining } = useMutation({
    mutationFn: () => api.post(`/invites/${token}/decline`).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.myInvites })
      setDeclined(true)
    },
    onError: (err: unknown) => toast.error('Could not decline', apiErrorMessage(err, 'Could not decline the invite.')),
  })

  const signedOut = !isAuthenticated || isGuest

  return (
    <div className="max-w-xl mx-auto space-y-6">
      <div className="glass-panel p-6 text-center">
        <div className="w-12 h-12 rounded-2xl bg-primary-500/10 border border-primary-500/20 flex items-center justify-center mx-auto mb-4">
          <UsersIcon size={22} className="text-primary-400" />
        </div>
        <h1 className="text-xl font-bold">Workspace invite</h1>

        {signedOut && (
          <>
            <p className="text-sm text-surface-400 mt-2">
              Sign in to see this invite and accept it. If you do not have an account yet, register with the email address the invite was sent to.
            </p>
            <Link to={`/login?redirect=/invite/${token}`} className="btn-primary inline-flex mt-5">
              Sign in to accept
            </Link>
          </>
        )}

        {!signedOut && isLoading && (
          <p className="text-sm text-surface-500 mt-4">Loading invite…</p>
        )}

        {!signedOut && error && (
          <>
            <p className="text-sm text-surface-400 mt-2">
              {apiErrorStatus(error) === 410
                ? 'This invite link has expired or was already used. Ask a workspace admin to send a fresh one.'
                : apiErrorMessage(error, 'This invite link is not valid.')}
            </p>
            <Link to="/invites" className="btn-primary inline-flex mt-5">See my invites</Link>
          </>
        )}

        {!signedOut && invite && joined && (
          <>
            <p className="text-sm text-surface-400 mt-2">
              You joined <span className="font-medium text-surface-200">{invite.workspace_name || 'the workspace'}</span> as {invite.role}.
            </p>
            <button onClick={() => navigate(`/workspaces/${invite.workspace_id}`)} className="btn-primary inline-flex mt-5">
              Open workspace
            </button>
          </>
        )}

        {!signedOut && invite && declined && (
          <>
            <p className="text-sm text-surface-400 mt-2">Invite declined. Nothing was changed.</p>
            <Link to="/dashboard" className="btn-primary inline-flex mt-5">Back to dashboard</Link>
          </>
        )}

        {!signedOut && invite && !joined && !declined && (
          <>
            <p className="text-sm text-surface-400 mt-2">
              {invite.invited_by_name ? `${invite.invited_by_name} invited you to join ` : 'You were invited to join '}
              <span className="font-medium text-surface-200">{invite.workspace_name || 'a workspace'}</span>
              {` as ${invite.role}.`}
            </p>
            {(invite.email || '').toLowerCase() !== (userEmail || '').toLowerCase() ? (
              <div className="mt-4 px-4 py-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-sm text-amber-300 text-left">
                This invite was sent to <span className="font-medium">{invite.email}</span>, but you are signed in as <span className="font-medium">{userEmail}</span>.
                Sign in with the invited address to accept it.
              </div>
            ) : (
              <>
                <p className="text-xs text-surface-500 mt-3 flex items-center justify-center gap-1.5">
                  <MailIcon size={13} /> Sent to {invite.email}
                  {invite.expires_at ? ` · expires ${invite.expires_at.slice(0, 10)}` : ''}
                </p>
                <div className="flex items-center justify-center gap-3 mt-5">
                  <button onClick={() => accept()} disabled={accepting || declining} className="btn-primary inline-flex items-center gap-1.5">
                    <CheckIcon size={15} /> {accepting ? 'Joining…' : 'Accept invite'}
                  </button>
                  <button
                    onClick={() => decline()}
                    disabled={accepting || declining}
                    className="text-sm px-4 py-2 rounded-lg border border-surface-700 text-surface-400 hover:text-red-400 hover:border-red-500/40 transition-colors inline-flex items-center gap-1.5"
                  >
                    <XIcon size={14} /> Decline
                  </button>
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  )
}
