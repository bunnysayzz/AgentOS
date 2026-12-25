import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BotIcon, LinkIcon, LogInIcon, ShieldCheckIcon, WorkflowIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { buildRunContinuePath, type RunChatKind } from '@/api/streaming'
import { keys } from '@/api/keys'
import { invalidateSpend } from '@/api/invalidateSpend'
import { apiErrorMessage } from '@/types/api'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { toast } from '@/stores/toastStore'

/**
 * Approvals inbox (#426): every parked decision in the workspace in
 * one place. The list comes from GET /workspaces/:id/approvals;
 * deciding reuses the endpoints that already own each decision
 * (connector approve/reject, run continue, workflow execution
 * approve), so four-eyes and audit stay exactly as they were.
 */

interface ApprovalItem {
  kind: 'connector' | 'run' | 'workflow'
  id: string
  created_at?: string | null
  expires_at?: string | null
  requested_by?: string | null
  // Connector writes
  connector_id?: string | null
  action_name?: string | null
  params?: Record<string, unknown>
  // Runs and workflow tool parks
  run_kind?: RunChatKind
  target_id?: string | null
  agent_name?: string | null
  workflow_id?: string
  workflow_name?: string | null
  approval_id?: string | null
  tool?: string | null
  args?: Record<string, unknown>
  reason?: string | null
  stale_reasons?: string[]
}

interface ApprovalsInbox {
  items: ApprovalItem[]
  counts: { connector: number; run: number; workflow: number; total: number }
  total: number
}

const SECTIONS: {
  kind: ApprovalItem['kind']
  title: string
  blurb: string
  icon: typeof LinkIcon
}[] = [
  {
    kind: 'connector',
    title: 'Connector writes',
    blurb: 'Write actions requested over the API. Approving runs the exact params shown, once. Requests expire after 24 hours.',
    icon: LinkIcon,
  },
  {
    kind: 'run',
    title: 'Agent runs',
    blurb: 'Runs parked at an approval gate before a tool call. Approve runs the tool as asked, reject sends the refusal back to the model.',
    icon: BotIcon,
  },
  {
    kind: 'workflow',
    title: 'Workflow executions',
    blurb: 'Executions waiting at an approval node or a parked tool call. The run continues from the gate once you decide.',
    icon: WorkflowIcon,
  },
]

function itemTitle(item: ApprovalItem): string {
  if (item.kind === 'connector') {
    return `${item.connector_id || 'connector'} · ${item.action_name || 'write'}`
  }
  if (item.kind === 'workflow') {
    return item.tool
      ? `${item.workflow_name || 'Workflow'} · ${item.tool}`
      : item.workflow_name || 'Workflow execution'
  }
  const who = item.agent_name || (item.run_kind === 'team' ? 'Agent team' : item.run_kind === 'orchestrator' ? 'Orchestrator' : 'Agent')
  return item.tool ? `${who} · ${item.tool}` : `${who} run`
}

function contextLink(item: ApprovalItem): { to: string; label: string } {
  if (item.kind === 'connector') return { to: '/connectors', label: 'Open Connectors' }
  if (item.kind === 'workflow') {
    return { to: `/workflows/${item.workflow_id}`, label: 'Open workflow' }
  }
  if (item.run_kind === 'agent' && item.target_id) {
    return { to: `/agents/${item.target_id}`, label: 'Open agent' }
  }
  return { to: '/playground', label: 'Open Playground' }
}

function whenLabel(iso?: string | null): string | null {
  if (!iso) return null
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return null
  return date.toLocaleString()
}

export default function Approvals() {
  const wsId = useWorkspaceId()
  const isGuest = useIsGuest()
  if (isGuest) {
    return (
      <div className="space-y-6">
        <PageHeader
          title="Approvals"
          subtitle="Every parked decision in this workspace, in one inbox."
        />
        <EmptyState
          icon={<LogInIcon size={28} className="text-surface-500" />}
          title="Sign in to see approvals"
          description="Approvals are decisions on your workspace's connector writes, agent runs and workflow executions, so they need a signed-in account."
          action={<Link to="/login?next=/approvals&reason=Approvals+need+an+account" className="btn-primary">Sign in</Link>}
        />
      </div>
    )
  }
  return (
    <RequireWorkspace title="Approvals" description="Select a workspace to see its pending approvals" wsId={wsId}>
      {(wsId) => <ApprovalsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function ApprovalsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const { canAdmin } = useWorkspaceRole(wsId)
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.approvalsInbox(wsId),
    queryFn: () =>
      api.get<ApprovalsInbox>(`/workspaces/${wsId}/approvals`).then((r) => r.data),
    refetchInterval: 15000,
  })
  const items = data?.items || []

  const decide = useMutation({
    mutationFn: ({ item, approve }: { item: ApprovalItem; approve: boolean }) => {
      const decision = approve ? 'approve' : 'reject'
      if (item.kind === 'connector') {
        return api
          .post(`/workspaces/${wsId}/connectors/approvals/${item.id}/${decision}`)
          .then((r) => r.data)
      }
      if (item.kind === 'workflow') {
        return api
          .post(`/workspaces/${wsId}/workflows/${item.workflow_id}/executions/${item.id}/approve`, { decision })
          .then((r) => r.data)
      }
      return api
        .post(
          buildRunContinuePath(item.run_kind || 'agent', wsId, item.target_id || '', item.id),
          {
            decision,
            // Bind the decision to the exact park on screen, so a
            // stale click cannot approve a later approval gate.
            ...(item.approval_id ? { approval_id: item.approval_id } : {}),
          },
        )
        .then((r) => r.data)
    },
    onSuccess: (result: { status?: string } | undefined, { approve }) => {
      qc.invalidateQueries({ queryKey: keys.approvalsInbox(wsId) })
      qc.invalidateQueries({ queryKey: keys.connectorApprovals(wsId) })
      invalidateSpend(qc, wsId)
      if (result?.status === 'paused' || result?.status === 'awaiting_approval') {
        toast.warning('Another approval is waiting', 'The run parked at its next gate. It is in this inbox now.')
      } else {
        toast.success(
          approve ? 'Approved' : 'Rejected',
          approve ? 'The parked action goes ahead.' : 'Nothing ran.',
        )
      }
    },
    onError: (err: unknown) => toast.error('Could not decide', apiErrorMessage(err)),
  })

  return (
    <div className="space-y-6">
      <PageHeader
        title="Approvals"
        subtitle="Every parked decision in this workspace, in one inbox."
        workspacePicker
      />

      {isLoading ? (
        <p className="text-sm text-surface-500">Loading approvals…</p>
      ) : isError ? (
        <div className="glass-panel p-5 space-y-3">
          <p className="text-sm text-red-400">{apiErrorMessage(error, 'Could not load approvals')}</p>
          <button type="button" className="btn-secondary text-sm" onClick={() => void refetch()}>
            Try again
          </button>
        </div>
      ) : items.length === 0 ? (
        <EmptyState
          icon={<ShieldCheckIcon size={28} className="text-surface-500" />}
          title="Nothing waiting for approval"
          description="Approvals land here from three places: connector writes requested over the API, agent runs parked at an approval gate, and workflow executions waiting at an approval node. When one parks, it shows up here and in the sidebar count."
          action={
            <div className="flex items-center gap-2 justify-center flex-wrap">
              <Link to="/connectors" className="btn-secondary">Connectors</Link>
              <Link to="/playground" className="btn-secondary">Playground</Link>
              <Link to="/workflows" className="btn-secondary">Workflows</Link>
            </div>
          }
        />
      ) : (
        SECTIONS.map((section) => {
          const sectionItems = items.filter((item) => item.kind === section.kind)
          if (!sectionItems.length) return null
          const SectionIcon = section.icon
          return (
            <div key={section.kind} className="glass-panel p-5 space-y-3" data-testid={`approvals-${section.kind}`}>
              <h3 className="font-medium flex items-center gap-2">
                <SectionIcon size={16} /> {section.title}
                <span className="chip text-[11px]">{sectionItems.length} pending</span>
              </h3>
              <p className="text-sm text-surface-400">{section.blurb}</p>
              {sectionItems.map((item) => {
                const payload = item.kind === 'connector' ? item.params : item.args
                const deciding =
                  decide.isPending && decide.variables?.item.id === item.id
                const workflowNeedsAdmin = item.kind === 'workflow' && !canAdmin
                const link = contextLink(item)
                const created = whenLabel(item.created_at)
                const expires = whenLabel(item.expires_at)
                return (
                  <div key={`${item.kind}-${item.id}`} className="rounded-xl bg-surface-800/50 p-3 space-y-2" data-testid={`approval-item-${item.id}`}>
                    <div className="flex flex-wrap items-center gap-2">
                      <p className="text-sm font-medium min-w-0 break-words">{itemTitle(item)}</p>
                      <span className="flex-1" />
                      <Link to={link.to} className="text-xs text-primary-400 hover:underline">
                        {link.label}
                      </Link>
                    </div>
                    {(created || expires) && (
                      <p className="text-xs text-surface-500">
                        {created ? `Waiting since ${created}` : ''}
                        {created && expires ? ' · ' : ''}
                        {expires ? `Expires ${expires}` : ''}
                      </p>
                    )}
                    {item.reason && (
                      <p className="text-xs text-surface-400 break-words">{item.reason}</p>
                    )}
                    {(item.stale_reasons || []).map((reason) => (
                      <p key={reason} className="text-xs text-amber-400 break-words">
                        Changed while parked: {reason}. Check the details before approving.
                      </p>
                    ))}
                    {payload && Object.keys(payload).length > 0 && (
                      <pre className="text-xs font-mono whitespace-pre-wrap break-words text-surface-300">
                        {JSON.stringify(payload, null, 2)}
                      </pre>
                    )}
                    {workflowNeedsAdmin ? (
                      <p className="text-xs text-surface-500">
                        Workflow approvals need a workspace admin to decide.
                      </p>
                    ) : (
                      <div className="flex gap-2 flex-wrap">
                        <button
                          type="button"
                          className="btn-primary text-sm py-1.5 px-3"
                          disabled={deciding}
                          onClick={() => decide.mutate({ item, approve: true })}
                          data-testid={`approve-${item.id}`}
                        >
                          {item.kind === 'connector' ? 'Approve and run' : 'Approve'}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary text-sm py-1.5 px-3 text-red-400"
                          disabled={deciding}
                          onClick={() => decide.mutate({ item, approve: false })}
                          data-testid={`reject-${item.id}`}
                        >
                          Reject
                        </button>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )
        })
      )}
    </div>
  )
}
