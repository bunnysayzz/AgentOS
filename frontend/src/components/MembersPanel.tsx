import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ActivityIcon, MailIcon, UserMinusIcon, UsersIcon } from '@/components/Icons'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useAuthStore } from '@/stores/authStore'
import { keys } from '@/api/keys'
import { ReauthStep } from '@/components/profile/DangerZone'

interface WorkspaceMember { user_id: string; username?: string; email?: string; role: string; created_at?: string; last_active_at?: string | null }

interface ActivityEntry { id: string; action: string; details?: string; created_at: string }

interface TeamInvite { id: string; email: string; role: string; status: string; created_at: string; expires_at?: string | null }

interface PendingTransfer {
  status: string; to_email?: string; to_user_id?: string; from_user_id?: string
  expires_at?: string | null; completes_at?: string | null; cooling_hours?: number
}

/** Invite email shape (#537): one @, a dotted domain, no spaces.
 * The old check was includes('@'), and the submit button stayed
 * disabled with no explanation for anything else. */
export function inviteEmailError(email: string): string {
  const value = email.trim()
  if (!value) return 'Enter an email address to invite.'
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) {
    return 'That does not look like an email address. Check it and try again, for example teammate@example.com.'
  }
  return ''
}

type ReauthAction =
  | { kind: 'role'; userId: string; role: string; label: string }
  | { kind: 'invite' }
  | { kind: 'resend'; inviteId: string }


/** People with access to one workspace: list, roles, remove, transfer,
 * leave, pending invites (resend/revoke) and the access log. Used on
 * the workspace page and on the sidebar Members page, so both surfaces
 * run the exact same controls. Guests never see it; the caller gates
 * on myRole. */
export default function MembersPanel({
  workspaceId,
  workspaceName,
  isPersonal,
  myRole,
}: {
  workspaceId: string
  workspaceName: string
  isPersonal: boolean
  myRole: string
}) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const myUserId = useAuthStore((s) => s.user?.id)
  const clearSelectedWorkspace = useWorkspaceStore((s) => s.clearSelectedWorkspace)
  const canManage = myRole === 'owner' || myRole === 'admin'
  const isOwner = myRole === 'owner'
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState('member')
  const [inviteError, setInviteError] = useState('')
  // The one-time link plus which invite it belongs to, so revoking
  // that invite clears the link instead of leaving a dead one on
  // screen (#455). inviteId is null when the response carried no id;
  // any revoke then clears it.
  const [createdInviteLink, setCreatedInviteLink] = useState<{ inviteId: string | null; link: string } | null>(null)
  const [linkCopied, setLinkCopied] = useState(false)
  const [reauthAction, setReauthAction] = useState<ReauthAction | null>(null)
  const [transferTarget, setTransferTarget] = useState<WorkspaceMember | null>(null)
  const [transferStep, setTransferStep] = useState(1)
  const [typedName, setTypedName] = useState('')
  const [typedEmail, setTypedEmail] = useState('')
  const [revokeKeys, setRevokeKeys] = useState(true)
  const [transferError, setTransferError] = useState('')

  const { data: members, isLoading: membersLoading } = useQuery({
    queryKey: keys.workspaceMembers(workspaceId),
    queryFn: () => api.get<WorkspaceMember[]>(`/workspaces/${workspaceId}/members`).then((r) => r.data),
    // Members are auth-only (backend 401s guests); don't even fetch for them.
    // A signed-in viewer of the demo workspace has no membership, so this
    // 403s for them - react-query holds the error quietly and the members
    // section below stays hidden (gated on myRole), so nothing shows.
    enabled: !!workspaceId,
  })

  const { data: transferData } = useQuery({
    queryKey: keys.workspaceTransfer(workspaceId),
    queryFn: () => api.get<{ transfer: PendingTransfer | null }>(`/workspaces/${workspaceId}/transfer`).then((r) => r.data),
    enabled: !!workspaceId && !isPersonal,
  })
  const pendingTransfer = transferData?.transfer ?? null
  const iAmTransferTarget = !!pendingTransfer && !!myUserId && pendingTransfer.to_user_id === myUserId

  const { data: securityStatus } = useQuery({
    queryKey: keys.securityStatus,
    queryFn: () => api.get('/users/me/security-status').then((r) => r.data),
    enabled: !!reauthAction || !!transferTarget,
  })
  const reauthMethods = securityStatus?.methods ?? { local_password: false, totp: false, email_code: false, firebase: true }

  const { data: transferReview } = useQuery({
    queryKey: keys.workspaceTransferReview(workspaceId),
    queryFn: () => api.get(`/workspaces/${workspaceId}/transfer/review`).then((r) => r.data),
    enabled: !!transferTarget,
  })

  const { data: invites, isLoading: invitesLoading } = useQuery({
    queryKey: keys.workspaceInvites(workspaceId),
    queryFn: () => api.get<TeamInvite[]>(`/workspaces/${workspaceId}/team/invites`).then((r) => r.data),
    enabled: !!workspaceId && canManage,
  })

  const { data: activity } = useQuery({
    queryKey: keys.workspaceActivity(workspaceId),
    queryFn: () => api.get<ActivityEntry[]>(`/workspaces/${workspaceId}/team/activity`, { params: { limit: 20 } }).then((r) => r.data),
    enabled: !!workspaceId && canManage,
  })

  const { mutate: sendInvite, isPending: sendingInvite } = useMutation({
    mutationFn: (payload: { email: string; role: string; reauth_token?: string }) =>
      api.post(`/workspaces/${workspaceId}/team/invites`, payload).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      setInviteEmail('')
      setInviteError('')
      // No email is sent (this app has no mail transport): the link below
      // is the invite. The token is shown once, at creation.
      if (data?.invite_token) {
        setCreatedInviteLink({
          inviteId: data.id ? String(data.id) : null,
          link: `${window.location.origin}/invite/${data.invite_token}`,
        })
        setLinkCopied(false)
      }
      toast.success('Invite created', 'No email is sent. Copy the link below and send it to them yourself.')
    },
    onError: (err: unknown) => setInviteError(apiErrorMessage(err, 'Could not send the invite.')),
  })

  const { mutate: cancelInvite } = useMutation({
    mutationFn: (inviteId: string) => api.post(`/workspaces/${workspaceId}/team/invites/${inviteId}/cancel`).then((r) => r.data),
    onSuccess: (_data, inviteId) => {
      // A revoked invite's one-time link must not stay on screen
      // looking copyable; it no longer works.
      setCreatedInviteLink((current) =>
        current && (current.inviteId === null || current.inviteId === inviteId) ? null : current,
      )
      setLinkCopied(false)
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      toast.success('Invite revoked', 'The invite link no longer works.')
    },
    onError: (err: unknown) => toast.error('Revoke failed', apiErrorMessage(err, 'Could not revoke the invite.')),
  })

  const { mutate: resendInvite } = useMutation({
    mutationFn: ({ inviteId, reauthToken }: { inviteId: string; reauthToken?: string }) =>
      (reauthToken
        ? api.post(`/workspaces/${workspaceId}/team/invites/${inviteId}/resend`, { reauth_token: reauthToken })
        : api.post(`/workspaces/${workspaceId}/team/invites/${inviteId}/resend`)
      ).then((r) => r.data),
    onSuccess: (data, vars) => {
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      if (data?.invite_token) {
        setCreatedInviteLink({
          inviteId: data.id ? String(data.id) : vars.inviteId,
          link: `${window.location.origin}/invite/${data.invite_token}`,
        })
        setLinkCopied(false)
      }
      toast.success('Invite resent', 'A fresh link is below. The old link no longer works.')
    },
    onError: (err: unknown) => toast.error('Resend failed', apiErrorMessage(err, 'Could not resend the invite.')),
  })

  const { mutate: startTransfer, isPending: startingTransfer } = useMutation({
    mutationFn: (reauthToken: string) => api.post(`/workspaces/${workspaceId}/transfer`, {
      user_id: transferTarget?.user_id,
      reauth_token: reauthToken,
      confirm_workspace_name: typedName,
      confirm_email: typedEmail,
      revoke_old_owner_keys: revokeKeys,
    }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceTransfer(workspaceId) })
      setTransferTarget(null)
      toast.success('Transfer started', 'Nothing has changed yet. The new owner must accept, then a 24 hour cooling period runs. You can cancel any time before it completes.')
    },
    onError: (err: unknown) => setTransferError(apiErrorMessage(err, 'Could not start the transfer.')),
  })

  const transferAction = (verb: 'accept' | 'decline' | 'cancel') =>
    api.post(`/workspaces/${workspaceId}/transfer/${verb}`).then((r) => r.data)
  const { mutate: doTransferAction } = useMutation({
    mutationFn: transferAction,
    onSuccess: (_data, verb) => {
      qc.invalidateQueries({ queryKey: keys.workspaceTransfer(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.workspaceMembers(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.workspace(workspaceId) })
      toast.success(
        verb === 'accept' ? 'Accepted. Cooling period started' : verb === 'decline' ? 'Transfer declined' : 'Transfer cancelled',
        verb === 'accept'
          ? 'Ownership moves after 24 hours unless the current owner cancels. You have no owner powers until then.'
          : 'Ownership has not changed.',
      )
    },
    onError: (err: unknown) => toast.error('Transfer update failed', apiErrorMessage(err, 'Could not update the transfer.')),
  })

  const { mutate: leaveWorkspace } = useMutation({
    mutationFn: () => api.post(`/workspaces/${workspaceId}/leave`),
    onSuccess: () => {
      clearSelectedWorkspace()
      qc.invalidateQueries({ queryKey: keys.workspaces })
      toast.success('Left workspace', 'You no longer have access to this workspace.')
      navigate('/workspaces')
    },
    onError: (err: unknown) => toast.error('Leave failed', apiErrorMessage(err, 'Could not leave the workspace.')),
  })

  const { mutate: removeMember } = useMutation({
    mutationFn: (userId: string) => api.delete(`/workspaces/${workspaceId}/members/${userId}`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceMembers(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.workspace(workspaceId) })
      toast.success('Member removed', 'The member no longer has access to this workspace.')
    },
    onError: (err: unknown) => {
      toast.error('Remove failed', apiErrorMessage(err, 'Could not remove the member.'))
    },
  })

  const { mutate: updateRole } = useMutation({
    mutationFn: ({ userId, role, reauthToken }: { userId: string; role: string; reauthToken?: string }) =>
      api.patch(`/workspaces/${workspaceId}/members/${userId}`, { role, ...(reauthToken ? { reauth_token: reauthToken } : {}) }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceMembers(workspaceId) })
      toast.success('Role updated', 'The member\'s role has been changed.')
    },
    onError: (err: unknown) => {
      toast.error('Update failed', apiErrorMessage(err, 'Could not update the role.'))
    },
  })

  const memberList: WorkspaceMember[] = Array.isArray(members) ? members : []

  return (
      <div id="members-section" className="glass-panel p-5">
        <div className="mb-3">
          <h3 className="font-medium flex items-center gap-2"><UsersIcon size={16} />Members{membersLoading ? '' : ` (${memberList.length})`}</h3>
          <p className="text-xs text-surface-500 mt-1">
            People with access to this workspace. Viewer can look but not run. Member can run and edit.
            Admin also manages members, providers, budget and API keys. Owner can transfer or delete the workspace.
            Agent teams are separate, under Agent Teams.
          </p>
        </div>
        {pendingTransfer && (
          <div className="mb-4 px-3 py-3 rounded-xl bg-amber-500/10 border border-amber-500/30 text-sm">
            <p className="font-medium text-amber-300">Ownership transfer pending</p>
            <p className="text-xs text-surface-400 mt-1">
              {pendingTransfer.status === 'pending_accept'
                ? `Waiting for ${pendingTransfer.to_email} to accept${pendingTransfer.expires_at ? ` by ${pendingTransfer.expires_at.slice(0, 10)}` : ''}. Ownership has not changed.`
                : `Accepted. Ownership moves to ${pendingTransfer.to_email} after the 24 hour cooling period${pendingTransfer.completes_at ? ` (${pendingTransfer.completes_at.slice(0, 16).replace('T', ' ')} UTC)` : ''} unless cancelled. The current owner stays owner until then.`}
            </p>
            <div className="flex flex-wrap gap-2 mt-2">
              {iAmTransferTarget && pendingTransfer.status === 'pending_accept' && (
                <>
                  <button className="btn-primary text-xs py-1.5 px-3" onClick={() => doTransferAction('accept')}>Accept ownership</button>
                  <button className="text-xs px-2.5 py-1.5 rounded-lg border border-surface-700 text-surface-300" onClick={() => doTransferAction('decline')}>Decline</button>
                </>
              )}
              {(isOwner || (iAmTransferTarget && pendingTransfer.status === 'cooling')) && (
                <button className="text-xs px-2.5 py-1.5 rounded-lg border border-surface-700 text-surface-300 hover:text-red-400" onClick={() => doTransferAction('cancel')}>
                  Cancel transfer
                </button>
              )}
            </div>
          </div>
        )}
        <div className="space-y-2">
          {membersLoading ? (
            <p className="py-4 text-center text-sm text-surface-500" aria-busy="true">Loading members...</p>
          ) : memberList.length === 0 ? (
            <div className="py-4 text-center">
              <p className="text-sm text-surface-500">No members yet. Invite someone below to add them.</p>
            </div>
          ) : (
            memberList.map((m) => {
              const isSelf = !!myUserId && m.user_id === myUserId
              const canEditThis = canManage && !isSelf && m.role !== 'owner' && (isOwner || m.role !== 'admin')
              return (
              <div key={m.user_id} className="flex flex-wrap items-center justify-between gap-2 py-2 px-3 rounded-xl bg-surface-800/50 hover:bg-surface-800 transition-colors">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="w-8 h-8 rounded-full bg-gradient-to-br from-primary-500/20 to-primary-600/20 flex items-center justify-center text-xs font-bold text-primary-400 flex-shrink-0">
                    {(m.username?.[0] || m.email?.[0] || '?').toUpperCase()}
                  </div>
                  <div className="min-w-0">
                    <span className="text-sm font-medium truncate block">{m.username || m.email || m.user_id}{isSelf ? ' (you)' : ''}</span>
                    <span className="text-xs text-surface-500 block truncate">
                      {m.email}
                      {m.last_active_at ? ` · last active ${m.last_active_at.slice(0, 10)}` : m.created_at ? ` · joined ${m.created_at.slice(0, 10)}` : ''}
                    </span>
                  </div>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0 flex-wrap">
                  {canEditThis || m.role === 'owner' ? (
                  <select
                    value={m.role}
                    aria-label={`Role for ${m.email || m.username || m.user_id}`}
                    onChange={(e) => {
                      if (e.target.value === m.role) return
                      if (e.target.value === 'admin') {
                        setReauthAction({ kind: 'role', userId: m.user_id, role: 'admin', label: m.email || m.username || m.user_id })
                      } else {
                        updateRole({ userId: m.user_id, role: e.target.value })
                      }
                    }}
                    className={cn(
                      'text-xs rounded-lg px-2 py-1 border transition-colors cursor-pointer',
                      m.role === 'owner' ? 'border-primary-500/30 bg-primary-500/10 text-primary-400' :
                      m.role === 'admin' ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-400' :
                      'border-surface-700 bg-surface-800 text-surface-400'
                    )}
                    disabled={m.role === 'owner'}
                  >
                    <option value="viewer">Viewer</option>
                    <option value="member">Member</option>
                    <option value="admin" disabled={!isOwner} title={isOwner ? undefined : 'Only the owner can grant admin'}>
                      {isOwner ? 'Admin' : 'Admin (owner only)'}
                    </option>
                    <option value="owner" disabled>Owner</option>
                  </select>
                  ) : (
                    <span className="text-xs rounded-lg px-2 py-1 border border-surface-700 bg-surface-800 text-surface-400 capitalize">{m.role}</span>
                  )}
                  {isOwner && !isSelf && m.role !== 'owner' && !isPersonal && (
                    <button
                      onClick={() => { setTransferTarget(m); setTransferStep(1); setTypedName(''); setTypedEmail(''); setRevokeKeys(true); setTransferError('') }}
                      className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-300 hover:text-primary-300 hover:border-primary-500/40 transition-colors"
                    >
                      Make owner
                    </button>
                  )}
                  {canEditThis && (
                    <button
                      onClick={() => confirm.danger('Remove member?', `Remove ${m.email || m.username} from "${workspaceName}"? They lose access right away, including through API keys. Their own Personal workspace is not touched. You can invite them again later.`, async () => removeMember(m.user_id))}
                      className="inline-flex items-center gap-1 text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-300 hover:text-red-400 hover:border-red-500/40 transition-colors"
                      title="Remove member"
                    >
                      <UserMinusIcon size={13} /> Remove
                    </button>
                  )}
                </div>
              </div>
              )
            })
          )}
        </div>
        {!isOwner && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-surface-500">Done with this workspace? Leaving removes your access right away.</p>
            <button
              onClick={() => confirm.danger('Leave workspace?', `Leave "${workspaceName}"? You lose access right away. An owner or admin can invite you again later.`, async () => leaveWorkspace())}
              className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-300 hover:text-red-400 hover:border-red-500/40 transition-colors"
            >
              Leave workspace
            </button>
          </div>
        )}
        {canManage && isPersonal && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <p className="text-sm text-surface-500">
              This is your Personal workspace, so nobody can be invited to it. Create a team workspace to work with others.
            </p>
          </div>
        )}
        {canManage && !isPersonal && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <h4 className="font-medium flex items-center gap-2 mb-1">
              <MailIcon size={15} />Pending invites{invitesLoading ? '' : ` (${Array.isArray(invites) ? invites.length : 0})`}
            </h4>
            <p className="text-xs text-surface-500 mb-3">
              Invite someone by email. No email is sent: copy the invite link after creating it and send it yourself. The link works for 7 days and only the invited address can accept it.
              {isOwner ? ' Inviting an admin needs you to confirm it is you again.' : ' Only the owner can invite an admin; admins invite viewers and members.'}
            </p>
            <form
              className="flex flex-wrap items-center gap-2 mb-3"
              noValidate
              onSubmit={(e) => {
                e.preventDefault()
                if (sendingInvite) return
                const error = inviteEmailError(inviteEmail)
                if (error) {
                  setInviteError(error)
                  return
                }
                setInviteError('')
                if (inviteRole === 'admin') setReauthAction({ kind: 'invite' })
                else sendInvite({ email: inviteEmail.trim(), role: inviteRole })
              }}
            >
              <input
                type="email"
                placeholder="teammate@example.com"
                value={inviteEmail}
                onChange={(e) => { setInviteEmail(e.target.value); if (inviteError) setInviteError('') }}
                onBlur={() => { if (inviteEmail.trim()) setInviteError(inviteEmailError(inviteEmail)) }}
                className="input-field flex-1 min-w-[200px] max-w-full py-2 text-sm"
                aria-label="Invite email"
                aria-invalid={!!inviteError}
                aria-describedby={inviteError ? 'invite-email-error' : undefined}
              />
              <select value={inviteRole} onChange={(e) => setInviteRole(e.target.value)} className="input-field w-40 py-2 text-sm" aria-label="Invite role">
                <option value="viewer">Viewer</option>
                <option value="member">Member</option>
                <option value="admin" disabled={!isOwner}>{isOwner ? 'Admin' : 'Admin (owner only)'}</option>
              </select>
              <button type="submit" disabled={sendingInvite} className="btn-primary text-xs py-2 px-3">
                {sendingInvite ? 'Creating…' : 'Create invite link'}
              </button>
            </form>
            {inviteError && (
              <div id="invite-email-error" role="alert" className="px-3 py-2.5 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm mb-3">{inviteError}</div>
            )}
            {createdInviteLink && (
              <div className="px-3 py-2.5 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-sm mb-3">
                <p className="text-emerald-300 font-medium mb-1.5">Invite link, copy it now. It is only shown once.</p>
                <div className="flex items-center gap-2">
                  <code className="flex-1 min-w-0 truncate text-xs text-surface-300 bg-surface-900/60 rounded-lg px-2 py-1.5">{createdInviteLink.link}</code>
                  <button
                    type="button"
                    onClick={() => { navigator.clipboard.writeText(createdInviteLink.link); setLinkCopied(true); setTimeout(() => setLinkCopied(false), 2000) }}
                    className="btn-primary text-xs py-1.5 px-3 flex-shrink-0"
                  >
                    {linkCopied ? 'Copied' : 'Copy link'}
                  </button>
                </div>
                <p className="text-xs text-surface-500 mt-1.5">Expires in 7 days. Only the invited email address can accept it.</p>
              </div>
            )}
            {Array.isArray(invites) && invites.length > 0 && (
              <div className="space-y-2">
                {invites.map((inv) => (
                  <div key={inv.id} className="flex flex-wrap items-center justify-between gap-2 py-2 px-3 rounded-xl bg-surface-800/50">
                    <div className="min-w-0">
                      <span className="text-sm font-medium truncate block">{inv.email}</span>
                      <span className="text-xs text-surface-500">{inv.role} · invited {inv.created_at?.slice(0, 10)}{inv.expires_at ? ` · expires ${inv.expires_at.slice(0, 10)}` : ''}</span>
                    </div>
                    <div className="flex items-center gap-2 flex-shrink-0">
                      {inv.role === 'admin' && !isOwner && (
                        <span className="text-xs text-surface-500 basis-full sm:basis-auto">Owner manages admin invites</span>
                      )}
                      <button
                        disabled={inv.role === 'admin' && !isOwner}
                        onClick={() => inv.role === 'admin' ? setReauthAction({ kind: 'resend', inviteId: inv.id }) : resendInvite({ inviteId: inv.id })}
                        className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-300 hover:text-primary-300 hover:border-primary-500/40 transition-colors"
                      >
                        Resend
                      </button>
                      <button
                        disabled={inv.role === 'admin' && !isOwner}
                        onClick={() => cancelInvite(inv.id)}
                        className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-400 hover:text-red-400 hover:border-red-500/40 transition-colors"
                      >
                        Revoke
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
            {invitesLoading ? (
              <p className="text-sm text-surface-500" aria-busy="true">Loading invites...</p>
            ) : Array.isArray(invites) && invites.length === 0 && (
              <p className="text-sm text-surface-500">No pending invites.</p>
            )}
          </div>
        )}
        {!canManage && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <h4 className="font-medium flex items-center gap-2 mb-1">
              <MailIcon size={15} />Pending invites
            </h4>
            <p className="text-sm text-surface-500">Only owners and admins can invite teammates. Ask a workspace admin to send the invite.</p>
          </div>
        )}
        {reauthAction && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label="Confirm admin grant">
            <div className="absolute inset-0 bg-black/60" onClick={() => setReauthAction(null)} />
            <div className="relative w-full max-w-md solid-panel p-6 max-h-[90vh] overflow-y-auto">
              <h3 className="text-base font-semibold mb-1">Grant admin access</h3>
              <p className="text-xs text-surface-500 mb-4">
                {reauthAction.kind === 'role'
                  ? `Making ${reauthAction.label} an admin of "${workspaceName}". Only the owner can do this.`
                  : reauthAction.kind === 'invite'
                    ? `Inviting ${inviteEmail} as an admin of "${workspaceName}". Only the owner can do this.`
                    : 'Resending an admin invite link. Only the owner can do this.'}
              </p>
              <ReauthStep
                purpose="admin_grant"
                methods={reauthMethods}
                onDone={(token) => {
                  const action = reauthAction
                  setReauthAction(null)
                  if (action.kind === 'role') updateRole({ userId: action.userId, role: action.role, reauthToken: token })
                  else if (action.kind === 'invite') sendInvite({ email: inviteEmail.trim(), role: 'admin', reauth_token: token })
                  else resendInvite({ inviteId: action.inviteId, reauthToken: token })
                }}
              />
              <button type="button" className="mt-3 text-xs text-surface-500" onClick={() => setReauthAction(null)}>Cancel</button>
            </div>
          </div>
        )}
        {transferTarget && (
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-label="Transfer ownership">
            <div className="absolute inset-0 bg-black/60" onClick={() => setTransferTarget(null)} />
            <div className="relative w-full max-w-md solid-panel p-6 max-h-[90vh] overflow-y-auto">
              <h3 className="text-base font-semibold mb-1">Transfer ownership</h3>
              <p className="text-xs text-surface-500 mb-4">
                Step {transferStep} of 3. This is never instant: {transferTarget.email} must accept,
                then a 24 hour cooling period runs. You stay owner until it completes and can cancel any time before then.
              </p>
              {transferStep === 1 && (
                <div className="space-y-3 text-sm">
                  <p className="text-surface-400">
                    Review your access first. You become an admin when the transfer completes.
                  </p>
                  <p className="text-xs text-surface-500">
                    Active sessions: {transferReview?.active_sessions ?? '…'} · API keys: {transferReview?.api_keys?.length ?? '…'}
                  </p>
                  {Array.isArray(transferReview?.api_keys) && transferReview.api_keys.map((k: { id: string; name?: string; key_prefix?: string; scopes?: string; last_used_at?: string }) => (
                    <p key={k.id} className="text-xs text-surface-500 break-words">
                      {k.name || 'API key'} · {k.key_prefix} · scopes {k.scopes || 'all'}
                      {k.last_used_at ? ` · last used ${String(k.last_used_at).slice(0, 10)}` : ' · never used'}
                    </p>
                  ))}
                  <label className="flex items-start gap-2 text-xs text-surface-400">
                    <input type="checkbox" checked={revokeKeys} onChange={(e) => setRevokeKeys(e.target.checked)} />
                    Revoke my API keys when the transfer completes (recommended)
                  </label>
                  <button type="button" className="btn-primary text-xs py-2 px-3 w-full" onClick={() => setTransferStep(2)}>
                    Continue
                  </button>
                </div>
              )}
              {transferStep === 2 && (
                <div className="space-y-3">
                  <label className="block">
                    <span className="text-xs text-surface-500 break-words">Type the workspace name: {workspaceName}</span>
                    <input className="input-field w-full py-2 text-sm" value={typedName} onChange={(e) => setTypedName(e.target.value)} aria-label="Type workspace name" />
                  </label>
                  <label className="block">
                    <span className="text-xs text-surface-500 break-words">Type the new owner email: {transferTarget.email}</span>
                    <input className="input-field w-full py-2 text-sm" value={typedEmail} onChange={(e) => setTypedEmail(e.target.value)} aria-label="Type new owner email" />
                  </label>
                  <button
                    type="button"
                    className="btn-primary text-xs py-2 px-3 w-full"
                    disabled={typedName !== workspaceName || typedEmail.trim().toLowerCase() !== (transferTarget.email || '').toLowerCase()}
                    onClick={() => setTransferStep(3)}
                  >
                    Continue
                  </button>
                </div>
              )}
              {transferStep === 3 && (
                <div className="space-y-3">
                  <ReauthStep
                    purpose="ownership_transfer"
                    methods={reauthMethods}
                    onDone={(token) => startTransfer(token)}
                  />
                  {startingTransfer && <p className="text-xs text-surface-500">Starting transfer…</p>}
                </div>
              )}
              {transferError && <p className="text-xs text-red-400 mt-3">{transferError}</p>}
              <button type="button" className="mt-3 text-xs text-surface-500" onClick={() => setTransferTarget(null)}>Cancel</button>
            </div>
          </div>
        )}
        {canManage && Array.isArray(activity) && activity.length > 0 && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <h4 className="font-medium flex items-center gap-2 mb-2">
              <ActivityIcon size={15} />Access log
            </h4>
            <ul className="space-y-1.5">
              {activity.slice(0, 10).map((a) => (
                <li key={a.id} className="text-xs text-surface-400 flex flex-wrap gap-x-2 min-w-0">
                  <span className="text-surface-500">{a.created_at?.slice(0, 10)}</span>
                  <span className="min-w-0 break-words">{a.details || a.action}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

  )
}
