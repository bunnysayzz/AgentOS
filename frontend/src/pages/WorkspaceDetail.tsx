import { useEffect, useState } from 'react'
import { useParams, Link, useNavigate } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ActivityIcon, ArchiveIcon, ArrowLeftIcon, BarChart3Icon, BotIcon, BrainIcon, CheckIcon, EditIcon, FileTextIcon, GitBranchIcon, KeyIcon, MailIcon, ServerIcon, SettingsIcon, Trash2Icon, TrendingUpIcon, UserMinusIcon, UsersIcon, WorkflowIcon, WrenchIcon, XIcon } from '@/components/Icons'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { describeFailure } from '@/utils/apiError'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useWorkspaces, type WorkspaceListItem } from '@/api/workspaces'
import { useIsGuest } from '@/utils/guest'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import { pickDefaultWorkspace } from '@/utils/defaultWorkspace'
import { keys } from '@/api/keys'

interface WorkspaceMember { user_id: string; username?: string; email?: string; role: string }

interface TeamInvite { id: string; email: string; role: string; status: string; created_at: string; expires_at?: string | null }

const tabs = [
  { label: 'Overview', key: 'overview', icon: SettingsIcon },
  { label: 'Agents', key: 'agents', icon: BotIcon, path: '/agents' },
  { label: 'Orchestrators', key: 'orchestrators', icon: GitBranchIcon, path: '/orchestrators' },
  { label: 'Workflows', key: 'workflows', icon: WorkflowIcon, path: '/workflows' },
  { label: 'Memory', key: 'memory', icon: BrainIcon, path: '/memory' },
  { label: 'Tools', key: 'tools', icon: WrenchIcon, path: '/tools' },
  { label: 'Prompts', key: 'prompts', icon: FileTextIcon, path: '/prompts' },
  { label: 'Secrets', key: 'secrets', icon: KeyIcon, path: '/secrets' },
  { label: 'Artifacts', key: 'artifacts', icon: ArchiveIcon, path: '/artifacts' },
  { label: 'Telemetry', key: 'telemetry', icon: ActivityIcon, path: '/telemetry' },
  { label: 'Graphs', key: 'graphs', icon: GitBranchIcon, path: '/graphs' },
  { label: 'Evaluations', key: 'evaluations', icon: BarChart3Icon, path: '/evaluations' },
  { label: 'A/B Testing', key: 'ab-testing', icon: TrendingUpIcon, path: '/ab-testing' },
  { label: 'Infrastructure', key: 'iac', icon: ServerIcon, path: '/iac' },
  { label: 'Members', key: 'members', icon: UsersIcon },
]

export default function WorkspaceDetail() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { workspaceId } = useParams<{ workspaceId: string }>()
  const setSelectedWorkspace = useWorkspaceStore((s) => s.setSelectedWorkspace)
  const isGuest = useIsGuest()
  const clearSelectedWorkspace = useWorkspaceStore((s) => s.clearSelectedWorkspace)
  const [editingName, setEditingName] = useState(false)
  const [renameValue, setRenameValue] = useState('')
  const [inviteEmail, setInviteEmail] = useState('')
  const [inviteRole, setInviteRole] = useState('member')
  const [inviteError, setInviteError] = useState('')
  const [createdInviteLink, setCreatedInviteLink] = useState('')
  const [linkCopied, setLinkCopied] = useState(false)

  const { data: workspace, isLoading } = useQuery({
    queryKey: keys.workspace(workspaceId),
    queryFn: () => api.get(`/workspaces/${workspaceId}`).then((r) => r.data),
    enabled: !!workspaceId,
  })

  // Where a dead id redirects to: the current demo workspace for guests,
  // the default own workspace for signed-in users. Both queries share
  // their cache keys with Layout and the switcher, so this is a cache
  // hit, not an extra request.
  const { data: demoWorkspace, isFetched: demoFetched } = useDemoWorkspace()
  const { data: workspaces, isFetched: workspacesFetched } = useWorkspaces()

  // A workspace id that loads nothing (deleted, the demo id after its
  // hourly reset rotated it, or a guest opening a private workspace)
  // used to strand the visitor on a dead end. Land on a working
  // workspace instead: the current demo workspace for guests, the
  // default own workspace for signed-in users, the list when neither
  // exists. The not-found panel below only shows while the target is
  // still resolving.
  useEffect(() => {
    if (isLoading || workspace) return
    if (isGuest) {
      if (!demoFetched) return
      if (demoWorkspace?.id) navigate(`/workspaces/${demoWorkspace.id}`, { replace: true })
      else navigate('/workspaces', { replace: true })
      return
    }
    if (!workspacesFetched) return
    const list: { id: string; name: string; is_demo?: boolean }[] = Array.isArray(workspaces) ? workspaces : []
    const target = pickDefaultWorkspace(list)
    if (target) navigate(`/workspaces/${target.id}`, { replace: true })
    else navigate('/workspaces', { replace: true })
  }, [isLoading, workspace, isGuest, demoWorkspace, demoFetched, workspaces, workspacesFetched, navigate])

  useEffect(() => {
    if (workspace?.id && workspace?.name) {
      setSelectedWorkspace(workspace.id)
    }
  }, [workspace, setSelectedWorkspace])

  const { data: members } = useQuery({
    queryKey: keys.workspaceMembers(workspaceId),
    queryFn: () => api.get<WorkspaceMember[]>(`/workspaces/${workspaceId}/members`).then((r) => r.data),
    // Members are auth-only (backend 401s guests); don't even fetch for them.
    // A signed-in viewer of the demo workspace has no membership, so this
    // 403s for them - react-query holds the error quietly and the members
    // section below stays hidden (gated on myRole), so nothing shows.
    enabled: !!workspaceId && !isGuest,
  })

  const { data: invites } = useQuery({
    queryKey: keys.workspaceInvites(workspaceId),
    queryFn: () => api.get<TeamInvite[]>(`/workspaces/${workspaceId}/team/invites`).then((r) => r.data),
    enabled: !!workspaceId && !isGuest,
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
      toast.success('Invite cancelled', 'The invite can no longer be accepted.')
    },
    onError: (err: unknown) => toast.error('Cancel failed', apiErrorMessage(err, 'Could not cancel the invite.')),
  })

  // Real counts for the overview cards. The page used to hardcode "-" for
  // agents/workflows/secrets (nothing ever fetched the numbers), and members
  // showed 0 for guests because the members list above is auth-only. The
  // stats endpoint is guest-readable (demo workspace only) and counts the
  // same way the list pages do, so the cards agree with what you see when
  // you open each tab.
  const { data: stats, isError: statsError, error: statsFailure, refetch: refetchStats } = useQuery({
    queryKey: keys.workspaceStats(workspaceId),
    queryFn: () => api.get(`/workspaces/${workspaceId}/stats`).then((r) => r.data),
    enabled: !!workspaceId,
  })
  // The counts used to sit on "…" forever when the stats request
  // failed: the pending placeholder doubled as the failure state, so
  // there was no error and no retry. The cards below show a dash once
  // the request has failed, and the banner here says why, with Retry.
  const statsFailureDetail = statsError ? describeFailure('Workspace stats', statsFailure) : undefined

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

  // Rename: keep every consumer in sync - workspace list, this page's data,
  // dashboard tiles, and the persisted sidebar selection.
  const { mutate: renameWorkspace, isPending: renaming } = useMutation({
    mutationFn: (name: string) => api.patch<{ name?: string }>(`/workspaces/${workspaceId}`, { name }).then((r) => r.data),
    onSuccess: (data) => {
      const newName = data?.name || renameValue
      qc.invalidateQueries({ queryKey: keys.workspaces })
      qc.invalidateQueries({ queryKey: keys.workspace(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setSelectedWorkspace(workspaceId!)
      setEditingName(false)
      toast.success('Workspace renamed', `Now called "${newName}".`)
    },
    onError: (err: unknown) => {
      toast.error('Rename failed', apiErrorMessage(err, 'Could not rename the workspace.'))
    },
  })

  // Delete: owner-only, destructive - clear the selection, drop caches, and
  // land on the list so Layout auto-selects the next workspace.
  const { mutate: deleteWorkspace, isPending: deleting } = useMutation({
    mutationFn: () => api.delete(`/workspaces/${workspaceId}`),
    onSuccess: () => {
      clearSelectedWorkspace()
      // Drop the row from the list cache at once, same reason as the
      // create append in Workspaces.tsx: the refetch can lag or fail
      // on a slow dyno, and the deleted row used to sit in the list
      // until a manual reload. The invalidate below still refetches
      // so the server stays the source of truth.
      qc.setQueryData<WorkspaceListItem[]>(keys.workspaces, (old) =>
        (Array.isArray(old) ? old : []).filter((ws) => ws.id !== workspaceId),
      )
      qc.invalidateQueries({ queryKey: keys.workspaces })
      qc.invalidateQueries({ queryKey: keys.workspace(workspaceId) })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      toast.success('Workspace deleted', 'It has been removed along with its data.')
      navigate('/workspaces')
    },
    onError: (err: unknown) => {
      toast.error('Delete failed', apiErrorMessage(err, 'Could not delete the workspace.'))
    },
  })

  const startRename = () => {
    setRenameValue(workspace?.name ?? '')
    setEditingName(true)
  }
  const handleDelete = () => {
    confirm.danger(
      'Delete Workspace?',
      `Permanently delete "${workspace?.name}" and everything inside it? This cannot be undone.`,
      async () => deleteWorkspace(),
    )
  }

  if (isLoading) {
    return (
      <div className="space-y-6 animate-pulse">
        <div className="h-8 w-64 bg-surface-800 rounded" />
        <div className="h-4 w-96 bg-surface-800 rounded" />
        <div className="grid grid-cols-4 gap-3">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-24 bg-surface-800 rounded-2xl" />
          ))}
        </div>
      </div>
    )
  }

  // Last resort only: the redirect effect above lands on a working
  // workspace as soon as its target is known, so this panel shows only
  // while that resolves (or when no workspace exists at all).
  if (!workspace) {
    return (
      <div className="flex flex-col items-center justify-center py-20">
        <p className="text-surface-500 text-lg">Workspace not found</p>
        <Link to="/workspaces" className="text-primary-400 hover:text-primary-300 mt-2">
          Back to workspaces
        </Link>
      </div>
    )
  }

  const memberList: WorkspaceMember[] = Array.isArray(members) ? members : []
  // A signed-in user with no membership here (the public demo workspace)
  // is a read-only viewer, not a member: the backend returns role null
  // for them, and the old `|| 'member'` fallback showed them member UI
  // (Add member button and all) that 403s on submit.
  const myRole = isGuest || !workspace.role ? 'guest' : workspace.role
  const canManage = myRole === 'owner' || myRole === 'admin'
  const isOwner = myRole === 'owner'

  return (
    <div className="space-y-6">
      {/* Back + Header */}
      <div>
        <Link
          to="/workspaces"
          className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200 transition-colors mb-3"
        >
          <ArrowLeftIcon size={14} />
          Back to workspaces
        </Link>
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 flex-1">
            {editingName ? (
              <form
                className="flex items-center gap-2"
                onSubmit={(e) => {
                  e.preventDefault()
                  if (renameValue.trim() && !renaming) renameWorkspace(renameValue.trim())
                }}
              >
                <input
                  autoFocus
                  value={renameValue}
                  onChange={(e) => setRenameValue(e.target.value)}
                  aria-label="Workspace name"
                  className="input-field max-w-xs"
                />
                <button type="submit" disabled={renaming || !renameValue.trim()} className="icon-btn" title="Save name">
                  <CheckIcon size={14} />
                </button>
                <button type="button" onClick={() => setEditingName(false)} className="icon-btn" title="Cancel">
                  <XIcon size={14} />
                </button>
              </form>
            ) : (
              <h1 className="text-[32px] font-extrabold flex items-center gap-2 break-words">
                {workspace.name}
                {canManage && (
                  <button onClick={startRename} className="icon-btn" title="Rename workspace">
                    <EditIcon size={14} />
                  </button>
                )}
              </h1>
            )}
            {workspace.description && (
              <p className="text-surface-400 text-sm mt-1">{workspace.description}</p>
            )}
          </div>
          <span className="chip flex-shrink-0">
            {myRole.charAt(0).toUpperCase() + myRole.slice(1)}
          </span>
        </div>
      </div>

      {/* Quick Stats - real counts from /workspaces/:id/stats. While the
          stats load, an ellipsis (not a dash) marks the value as pending:
          the old hardcoded "-" read as "no data" next to content that
          actually exists. A failed stats request shows a dash instead,
          plus the error banner below with the reason and a Retry. */}
      {statsError && (
        <div className="rounded-xl bg-red-500/10 border border-red-500/20 px-4 py-3 text-sm flex flex-wrap items-center gap-3" role="alert">
          <span className="flex-1 min-w-0 text-red-300">
            Could not load the workspace counts
            {statsFailureDetail?.status != null ? ` (${statsFailureDetail.status})` : ''}
            {statsFailureDetail?.message ? `: ${statsFailureDetail.message}` : ''}.
          </span>
          <button
            type="button"
            onClick={() => { void refetchStats() }}
            className="px-3 py-1.5 rounded-lg bg-red-500/15 hover:bg-red-500/25 border border-red-500/30 text-red-200 text-xs font-semibold transition-colors flex-shrink-0"
          >
            Retry
          </button>
        </div>
      )}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="card">
          <BotIcon className="w-5 h-5 text-emerald-400 mb-2" />
          <p data-testid="stat-agents" className="text-lg font-semibold">{typeof stats?.agent_count === 'number' ? stats.agent_count : statsError ? '–' : '…'}</p>
          <p className="text-xs text-surface-500">Agents</p>
        </div>
        <div className="card">
          <WorkflowIcon className="w-5 h-5 text-primary-400 mb-2" />
          <p data-testid="stat-workflows" className="text-lg font-semibold">{typeof stats?.workflow_count === 'number' ? stats.workflow_count : statsError ? '–' : '…'}</p>
          <p className="text-xs text-surface-500">Workflows</p>
        </div>
        <div className="card">
          <UsersIcon className="w-5 h-5 text-primary-400 mb-2" />
          <p data-testid="stat-members" className="text-lg font-semibold">{typeof stats?.member_count === 'number' ? stats.member_count : statsError ? '–' : '…'}</p>
          <p className="text-xs text-surface-500">Members</p>
        </div>
        <div className="card">
          <KeyIcon className="w-5 h-5 text-amber-400 mb-2" />
          <p data-testid="stat-secrets" className="text-lg font-semibold">{typeof stats?.secret_count === 'number' ? stats.secret_count : statsError ? '–' : '…'}</p>
          <p className="text-xs text-surface-500">Secrets</p>
        </div>
      </div>

      {/* Domain Tabs */}
      <div>
        <h2 className="text-sm font-semibold text-surface-400 uppercase tracking-wider mb-3">Workspace Domains</h2>
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
          {/* The Members tab has no page of its own: it scrolls to the
              members section further down this page. It used to link
              to this same page, a no-op click. Guests never see the
              members section, so the tab is hidden for them too. */}
          {tabs.filter((t) => t.key !== 'overview' && !(t.key === 'members' && myRole === 'guest')).map((tab) => (
            tab.key === 'members' ? (
              <button
                key={tab.key}
                type="button"
                onClick={() => document.getElementById('members-section')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })}
                className="card flex items-center gap-3 group text-left"
              >
                <tab.icon className="w-4.5 h-4.5 text-surface-400 group-hover:text-primary-400 transition-colors flex-shrink-0" size={18} />
                <span className="text-sm text-surface-300 group-hover:text-white transition-colors min-w-0 truncate" title={tab.label}>
                  {tab.label}
                </span>
              </button>
            ) : (
              <Link
                key={tab.key}
                to={`/workspaces/${workspaceId}${tab.path || ''}`}
                className="card flex items-center gap-3 group"
              >
                <tab.icon className="w-4.5 h-4.5 text-surface-400 group-hover:text-primary-400 transition-colors flex-shrink-0" size={18} />
                <span className="text-sm text-surface-300 group-hover:text-white transition-colors min-w-0 truncate" title={tab.label}>
                  {tab.label}
                </span>
              </Link>
            )
          ))}
        </div>
      </div>

      {/* Members Section - members only; guests never manage members, and
          a signed-in viewer of the demo workspace has no membership, so
          the panel stays hidden for them too. */}
      {myRole !== 'guest' && (
      <div id="members-section" className="glass-panel p-5">
        <div className="mb-3">
          <h3 className="font-medium flex items-center gap-2"><UsersIcon size={16} />Members ({memberList.length})</h3>
        </div>
        <div className="space-y-2">
          {memberList.length === 0 ? (
            <div className="py-4 text-center">
              <p className="text-sm text-surface-500">No members yet. Invite someone below to add them.</p>
            </div>
          ) : (
            memberList.map((m) => (
              <div key={m.user_id} className="flex items-center justify-between py-2 px-3 rounded-xl bg-surface-800/50 hover:bg-surface-800 transition-colors group">
                <div className="flex items-center gap-3 min-w-0">
                  <div className="w-8 h-8 rounded-full bg-gradient-to-br from-primary-500/20 to-primary-600/20 flex items-center justify-center text-xs font-bold text-primary-400 flex-shrink-0">
                    {(m.username?.[0] || m.email?.[0] || '?').toUpperCase()}
                  </div>
                  <div className="min-w-0">
                    <span className="text-sm font-medium truncate block">{m.username || m.email || m.user_id}</span>
                    <span className="text-xs text-surface-500">{m.email}</span>
                  </div>
                </div>
                <div className="flex items-center gap-2 flex-shrink-0">
                  {/* Role selector */}
                  <select
                    value={m.role}
                    onChange={(e) => {
                      // No-op when the option didn't actually change.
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
                  {m.role !== 'owner' && (
                    <button
                      onClick={() => confirm.danger('Remove Member?',`Remove this member from the workspace? This cannot be undone.`,async () => removeMember(m.user_id))}
                      className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 opacity-0 group-hover:opacity-100 transition-all"
                      title="Remove member"
                    >
                      <UserMinusIcon size={14} />
                    </button>
                  )}
                </div>
              </div>
            ))
          )}
        </div>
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
                    <button
                      onClick={() => cancelInvite(inv.id)}
                      className="text-xs px-2.5 py-1 rounded-lg border border-surface-700 text-surface-400 hover:text-red-400 hover:border-red-500/40 transition-colors flex-shrink-0"
                    >
                      Cancel
                    </button>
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
      </div>

      )}
      {/* Danger Zone - owner only */}
      {isOwner && (
        <div className="rounded-2xl border border-red-500/20 bg-red-500/[0.03] p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div className="min-w-0">
            <h3 className="font-medium text-red-300 flex items-center gap-2">
              <Trash2Icon size={15} />
              Delete workspace
            </h3>
            <p className="text-sm text-surface-500 mt-0.5">
              Permanently removes “{workspace.name}” with its agents, workflows, prompts, tools and data. Only the owner can do this.
            </p>
          </div>
          <button
            onClick={handleDelete}
            disabled={deleting}
            className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl text-sm font-medium bg-red-500/10 border border-red-500/30 text-red-400 hover:bg-red-500/20 hover:border-red-500/50 disabled:opacity-50 transition-all flex-shrink-0"
          >
            {deleting ? (
              <div className="w-4 h-4 border-2 border-red-400/30 border-t-red-400 rounded-full animate-spin" />
            ) : (
              <Trash2Icon size={14} />
            )}
            {deleting ? 'Deleting…' : 'Delete workspace'}
          </button>
        </div>
      )}

    </div>
  )
}
