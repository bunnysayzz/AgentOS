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

interface WorkspaceMember { user_id: string; username?: string; email?: string; role: string; created_at?: string; last_active_at?: string | null }

interface ActivityEntry { id: string; action: string; details?: string; created_at: string }

interface TeamInvite { id: string; email: string; role: string; status: string; created_at: string; expires_at?: string | null }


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
  const [createdInviteLink, setCreatedInviteLink] = useState('')
  const [linkCopied, setLinkCopied] = useState(false)

  const { data: members } = useQuery({
    queryKey: keys.workspaceMembers(workspaceId),
    queryFn: () => api.get<WorkspaceMember[]>(`/workspaces/${workspaceId}/members`).then((r) => r.data),
    // Members are auth-only (backend 401s guests); don't even fetch for them.
    // A signed-in viewer of the demo workspace has no membership, so this
    // 403s for them - react-query holds the error quietly and the members
    // section below stays hidden (gated on myRole), so nothing shows.
    enabled: !!workspaceId,
  })

  const { data: invites } = useQuery({
    queryKey: keys.workspaceInvites(workspaceId),
    queryFn: () => api.get<TeamInvite[]>(`/workspaces/${workspaceId}/team/invites`).then((r) => r.data),
    enabled: !!workspaceId,
  })

  const { data: activity } = useQuery({
    queryKey: keys.workspaceActivity(workspaceId),
    queryFn: () => api.get<ActivityEntry[]>(`/workspaces/${workspaceId}/team/activity`, { params: { limit: 20 } }).then((r) => r.data),
    enabled: !!workspaceId,
  })

  const { mutate: sendInvite, isPending: sendingInvite } = useMutation({
    mutationFn: (payload: { email: string; role: string }) =>
      api.post(`/workspaces/${workspaceId}/team/invites`, payload).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      setInviteEmail('')
      setInviteError('')
      // No email is sent (this app has no mail transport): the link below
      // is the invite. The token is shown once, at creation.
      if (data?.invite_token) {
        setCreatedInviteLink(`${window.location.origin}/invite/${data.invite_token}`)
        setLinkCopied(false)
      }
      toast.success('Invite created', 'No email is sent. Copy the link below and send it to them yourself.')
    },
    onError: (err: unknown) => setInviteError(apiErrorMessage(err, 'Could not send the invite.')),
  })

  const { mutate: cancelInvite } = useMutation({
    mutationFn: (inviteId: string) => api.post(`/workspaces/${workspaceId}/team/invites/${inviteId}/cancel`).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      toast.success('Invite revoked', 'The invite link no longer works.')
    },
    onError: (err: unknown) => toast.error('Revoke failed', apiErrorMessage(err, 'Could not revoke the invite.')),
  })

  const { mutate: resendInvite } = useMutation({
    mutationFn: (inviteId: string) => api.post(`/workspaces/${workspaceId}/team/invites/${inviteId}/resend`).then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.workspaceInvites(workspaceId) })
      if (data?.invite_token) {
        setCreatedInviteLink(`${window.location.origin}/invite/${data.invite_token}`)
        setLinkCopied(false)
      }
      toast.success('Invite resent', 'A fresh link is below. The old link no longer works.')
    },
    onError: (err: unknown) => toast.error('Resend failed', apiErrorMessage(err, 'Could not resend the invite.')),
  })

  const { mutate: transferOwnership } = useMutation({
    mutationFn: (userId: string) => api.post(`/workspaces/${workspaceId}/transfer`, { user_id: userId }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceMembers(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.workspace(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.workspaces })
      toast.success('Ownership transferred', 'You are now an admin of this workspace.')
    },
    onError: (err: unknown) => toast.error('Transfer failed', apiErrorMessage(err, 'Could not transfer ownership.')),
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
    mutationFn: ({ userId, role }: { userId: string; role: string }) => api.patch(`/workspaces/${workspaceId}/members/${userId}`, { role }).then((r) => r.data),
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
          <h3 className="font-medium flex items-center gap-2"><UsersIcon size={16} />Members ({memberList.length})</h3>
          <p className="text-xs text-surface-500 mt-1">
            People with access to this workspace. Viewer can look but not run. Member can run and edit.
            Admin also manages members, providers, budget and API keys. Owner can transfer or delete the workspace.
            Agent teams are separate, under Agent Teams.
          </p>
        </div>
        <div className="space-y-2">
          {memberList.length === 0 ? (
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
                      if (e.target.value !== m.role) updateRole({ userId: m.user_id, role: e.target.value })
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
                    <option value="admin">Admin</option>
                    <option value="owner" disabled>Owner</option>
                  </select>
                  ) : (
                    <span className="text-xs rounded-lg px-2 py-1 border border-surface-700 bg-surface-800 text-surface-400 capitalize">{m.role}</span>
                  )}
                  {isOwner && !isSelf && m.role !== 'owner' && !isPersonal && (
                    <button
                      onClick={() => confirm.danger('Transfer ownership?', `Make ${m.email || m.username} the owner of "${workspaceName}"? You become an admin. Only the new owner can transfer it back or delete the workspace.`, async () => transferOwnership(m.user_id))}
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
        {canManage && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <h4 className="font-medium flex items-center gap-2 mb-1">
              <MailIcon size={15} />Pending invites ({Array.isArray(invites) ? invites.length : 0})
            </h4>
            <p className="text-xs text-surface-500 mb-3">
              Invite someone by email. No email is sent: copy the invite link after creating it and send it yourself. The link works for 7 days and only the invited address can accept it.
            </p>
            <form
              className="flex flex-wrap items-center gap-2 mb-3"
              onSubmit={(e) => { e.preventDefault(); if (inviteEmail.includes('@') && !sendingInvite) sendInvite({ email: inviteEmail.trim(), role: inviteRole }) }}
            >
              <input
                type="email"
                placeholder="teammate@example.com"
                value={inviteEmail}
                onChange={(e) => setInviteEmail(e.target.value)}
                className="input-field flex-1 min-w-[200px] py-2 text-sm"
                aria-label="Invite email"
              />
              <select value={inviteRole} onChange={(e) => setInviteRole(e.target.value)} className="input-field w-32 py-2 text-sm" aria-label="Invite role">
                <option value="viewer">Viewer</option>
                <option value="member">Member</option>
                <option value="admin">Admin</option>
              </select>
              <button type="submit" disabled={!inviteEmail.includes('@') || sendingInvite} className="btn-primary text-xs py-2 px-3">
                {sendingInvite ? 'Sending…' : 'Send invite'}
              </button>
            </form>
            {inviteError && (
              <div className="px-3 py-2.5 rounded-xl bg-red-500/10 border border-red-500/20 text-red-400 text-sm mb-3">{inviteError}</div>
            )}
            {createdInviteLink && (
              <div className="px-3 py-2.5 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-sm mb-3">
                <p className="text-emerald-300 font-medium mb-1.5">Invite link, copy it now. It is only shown once.</p>
                <div className="flex items-center gap-2">
                  <code className="flex-1 min-w-0 truncate text-xs text-surface-300 bg-surface-900/60 rounded-lg px-2 py-1.5">{createdInviteLink}</code>
                  <button
                    type="button"
                    onClick={() => { navigator.clipboard.writeText(createdInviteLink); setLinkCopied(true); setTimeout(() => setLinkCopied(false), 2000) }}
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
                  <div key={inv.id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50">
                    <div className="min-w-0">
                      <span className="text-sm font-medium truncate block">{inv.email}</span>
                      <span className="text-xs text-surface-500">{inv.role} · invited {inv.created_at?.slice(0, 10)}{inv.expires_at ? ` · expires ${inv.expires_at.slice(0, 10)}` : ''}</span>
                    </div>
                    <div className="flex items-center gap-2 flex-shrink-0">
                      <button
                        onClick={() => resendInvite(inv.id)}
                        className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-300 hover:text-primary-300 hover:border-primary-500/40 transition-colors"
                      >
                        Resend
                      </button>
                      <button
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
            {Array.isArray(invites) && invites.length === 0 && (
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
        {canManage && Array.isArray(activity) && activity.length > 0 && (
          <div className="mt-6 pt-5 border-t border-surface-700/30">
            <h4 className="font-medium flex items-center gap-2 mb-2">
              <ActivityIcon size={15} />Access log
            </h4>
            <ul className="space-y-1.5">
              {activity.slice(0, 10).map((a) => (
                <li key={a.id} className="text-xs text-surface-400 flex flex-wrap gap-x-2">
                  <span className="text-surface-500">{a.created_at?.slice(0, 10)}</span>
                  <span>{a.details || a.action}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>

  )
}
