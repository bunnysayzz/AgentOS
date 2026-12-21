import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import api from '@/services/api'
import { fetchMyInvites } from '@/services/graphql'
import { apiErrorMessage } from '@/types/api'
import { apiErrorStatus } from '@/utils/apiError'
import { toast } from '@/stores/toastStore'
import { CheckIcon, MailIcon, UsersIcon, XIcon } from '@/components/Icons'
import { keys } from '@/api/keys'
import { useIsGuest } from '@/utils/guest'

export interface MyInvite {
  id: string
  workspace_id: string
  workspace_name?: string | null
  email: string
  role: string
  invited_by_name?: string | null
  expires_at?: string | null
  created_at: string
}

interface MyInvitesProps {
  // On the /invites page an empty list gets a plain empty state. On the
  // dashboard the section stays hidden until there is something to show.
  emptyText?: string
  // Dashboard use: render the section panel (heading + See all) around
  // the list. The panel only renders when invites exist, so the
  // Dashboard needs no query of its own to gate the section: this
  // component already fetches the same keys.myInvites key.
  panel?: boolean
}

export default function MyInvites({ emptyText, panel }: MyInvitesProps) {
  const isGuest = useIsGuest()
  const qc = useQueryClient()
  // Workspace of the invite just accepted, for the onward link below.
  const [joinedWorkspace, setJoinedWorkspace] = useState<{ id: string; name: string } | null>(null)
  const { data, isLoading, error } = useQuery({
    queryKey: keys.myInvites,
    queryFn: () => fetchMyInvites(),
    enabled: !isGuest,
    retry: false,
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: keys.myInvites })
    qc.invalidateQueries({ queryKey: keys.workspaces })
    qc.invalidateQueries({ queryKey: keys.dashboardStats() })
  }

  // Accept/decline go through the workspace-scoped endpoint by invite id:
  // the /invites/mine list never carries the raw token (it is only shown
  // once, at creation), and the endpoint checks the invited email, so a
  // leaked id cannot be used by the wrong account.
  const { mutate: accept, isPending: accepting } = useMutation({
    mutationFn: (inv: MyInvite) =>
      api.post(`/workspaces/${inv.workspace_id}/team/invites/accept`, { invite_id: inv.id }).then((r) => r.data),
    onSuccess: (_data, inv) => {
      invalidate()
      setJoinedWorkspace({ id: inv.workspace_id, name: inv.workspace_name || 'the workspace' })
      toast.success('Invite accepted', 'You are now a member of the workspace.')
    },
    onError: (err: unknown) => toast.error('Could not accept', apiErrorMessage(err, 'Could not accept the invite.')),
  })

  const { mutate: decline, isPending: declining } = useMutation({
    mutationFn: (inv: MyInvite) =>
      api.post(`/invites/by-id/${inv.id}/decline`).then((r) => r.data),
    onSuccess: () => {
      invalidate()
      toast.success('Invite declined', 'The invite is gone.')
    },
    onError: (err: unknown) => toast.error('Could not decline', apiErrorMessage(err, 'Could not decline the invite.')),
  })

  const invites: MyInvite[] = Array.isArray(data) ? data : []

  // Onward link to the workspace just joined. The accepted invite
  // leaves the list on refresh, so the banner lives outside the
  // per-invite rows and stays visible after the row is gone.
  const joinedBanner = joinedWorkspace ? (
    <div className="flex items-center justify-between gap-3 py-3 px-4 rounded-xl bg-emerald-500/10 border border-emerald-500/20">
      <p className="text-sm text-emerald-300">
        You joined {joinedWorkspace.name}.
      </p>
      <Link
        to={`/workspaces/${joinedWorkspace.id}`}
        className="text-sm font-medium text-primary-400 hover:text-primary-300 whitespace-nowrap"
      >
        Open workspace
      </Link>
    </div>
  ) : null

  // Guests and signed-out users have no invites to list.
  if (isGuest) return null
  if (error && (apiErrorStatus(error) === 401 || apiErrorStatus(error) === 403)) return null
  if (error && emptyText) {
    return <p className="text-sm text-surface-500">Could not load invites right now. Refresh the page to try again.</p>
  }
  if (isLoading) return null
  if (invites.length === 0) {
    if (joinedBanner) return <div className="space-y-2">{joinedBanner}</div>
    if (!emptyText) return null
    return <p className="text-sm text-surface-500">{emptyText}</p>
  }

  const list = (
    <div className="space-y-2">
      {joinedBanner}
      {invites.map((inv) => (
        <div key={inv.id} className="flex items-center justify-between gap-3 py-3 px-4 rounded-xl bg-surface-800/50">
          <div className="min-w-0">
            <p className="text-sm font-medium truncate">
              {inv.workspace_name || 'A workspace'}
              <span className="text-surface-500 font-normal"> · {inv.role}</span>
            </p>
            <p className="text-xs text-surface-500 truncate">
              {inv.invited_by_name ? `Invited by ${inv.invited_by_name}` : 'Invited by a workspace admin'}
              {inv.expires_at ? ` · expires ${inv.expires_at.slice(0, 10)}` : ''}
            </p>
          </div>
          <div className="flex items-center gap-2 flex-shrink-0">
            <button
              onClick={() => accept(inv)}
              disabled={accepting || declining}
              className="btn-primary text-xs py-1.5 px-3 inline-flex items-center gap-1"
            >
              <CheckIcon size={13} /> Accept
            </button>
            <button
              onClick={() => decline(inv)}
              disabled={accepting || declining}
              className="text-xs px-3 py-1.5 rounded-lg border border-surface-700 text-surface-400 hover:text-red-400 hover:border-red-500/40 transition-colors inline-flex items-center gap-1"
            >
              <XIcon size={13} /> Decline
            </button>
          </div>
        </div>
      ))}
      <p className="text-xs text-surface-500 flex items-center gap-1.5 pt-1">
        <MailIcon size={13} /> Invites are addressed to your signed-in email. A link sent to a different address cannot be accepted here.
      </p>
    </div>
  )

  if (!panel) return list
  return (
    <div className="glass-panel p-6">
      <div className="flex items-center gap-2 mb-4">
        <UsersIcon size={16} className="text-primary-400" />
        <h2 className="microlabel">Invites for you</h2>
        <Link to="/invites" className="ml-auto text-xs text-primary-400 hover:text-primary-300">See all</Link>
      </div>
      {list}
    </div>
  )
}
