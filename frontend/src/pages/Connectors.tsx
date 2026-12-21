import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  CheckCircleIcon, CheckIcon, CodeIcon, DatabaseIcon, GlobeIcon, LinkIcon, MailIcon, MessageSquareIcon, PlayIcon, PlusIcon, SearchIcon, ServerIcon, Trash2Icon, XCircleIcon,
} from '@/components/Icons'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { apiErrorDetail } from '@/utils/apiError'
import { cn } from '@/utils/cn'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import RequireWorkspace from '@/components/RequireWorkspace'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge } from '@/components/StaleBadge'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'

// Connector catalog shapes, from GET /workspaces/{id}/connectors.
// The api client base URL already carries /api/v1, so paths here
// start at /workspaces like every other page.
interface ConnectorAuthField {
  key: string
  label: string
  type: string
  required: boolean
  help?: string
}

interface ConnectorAction {
  name: string
  description?: string
  params_schema?: Record<string, unknown> | null
  write?: boolean
}

interface ConnectorConnection {
  id: string
  name?: string
  status?: string
  health?: string
  last_tested_at?: string | null
  last_error?: string | null
  created_at?: string
  tool_count?: number
}

interface Connector {
  id: string
  name: string
  description?: string
  category?: string
  auth_type?: string
  auth_fields?: ConnectorAuthField[]
  actions?: ConnectorAction[]
  connected?: boolean
  connections?: ConnectorConnection[]
}

interface ParamField {
  name: string
  label: string
  type: string
  required: boolean
  description: string
  enumValues: string[]
  defaultValue: string
}

const AUTH_LABELS: Record<string, string> = {
  api_key: 'API key',
  apikey: 'API key',
  bearer: 'Bearer token',
  token: 'Token',
  oauth: 'OAuth',
  oauth2: 'OAuth',
  basic: 'Username and password',
  none: 'No key needed',
  '': 'No key needed',
}

function authLabel(authType?: string): string {
  const key = (authType || '').toLowerCase()
  return AUTH_LABELS[key] ?? (authType as string)
}

// Secret fields stay masked even if the catalog forgets to say
// type password: anything that looks like a key or token is one.
function isSecretField(field: ConnectorAuthField): boolean {
  return field.type === 'password' || /key|token|secret|password/i.test(field.key)
}

function formatDate(value?: string): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString()
}

// The try-action form is built from the action params_schema, one
// field per property, like the Tools test run. Handles a plain JSON
// schema ({ properties, required }), a wrapped one
// ({ parameters: { properties, required } }), and a flat map of
// name to type or name to { type, required, description }.
function fieldsFromSchema(schema: Record<string, unknown> | null | undefined): ParamField[] {
  if (!schema || typeof schema !== 'object') return []
  const wrapped = schema.parameters as Record<string, unknown> | undefined
  const top = wrapped && typeof wrapped === 'object' ? wrapped : schema
  const required = new Set(
    Array.isArray(top.required) ? (top.required as unknown[]).map(String) : [],
  )
  const props = top.properties as Record<string, unknown> | undefined
  const entries: [string, unknown][] = props && typeof props === 'object'
    ? Object.entries(props)
    : Object.entries(top).filter(([name]) => !['type', 'required', 'properties', 'parameters'].includes(name))
  return entries.map(([name, raw]) => {
    const prop = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
    const type = typeof raw === 'string'
      ? raw
      : typeof prop.type === 'string' ? prop.type : 'string'
    return {
      name,
      label: typeof prop.title === 'string' && prop.title ? prop.title : name,
      type,
      required: required.has(name) || prop.required === true,
      description: typeof prop.description === 'string' ? prop.description : '',
      enumValues: Array.isArray(prop.enum) ? (prop.enum as unknown[]).map(String) : [],
      defaultValue: prop.default === undefined || prop.default === null ? '' : String(prop.default),
    }
  })
}


interface ConnectorApproval {
  id: string
  connector_id?: string | null
  action_name: string
  params?: Record<string, unknown>
  status: string
  requested_by?: string | null
  expires_at?: string | null
}

/**
 * Pending connector writes requested over GraphQL. A write never
 * runs from the API key that asked: a member reviews the exact
 * params here and approves or rejects. Four-eyes is enforced by
 * the server; the error toast says so when it blocks you.
 */
function ApprovalsPanel({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const { data } = useQuery({
    queryKey: keys.connectorApprovals(wsId),
    queryFn: () =>
      api
        .get<{ approvals: ConnectorApproval[] }>(
          `/workspaces/${wsId}/connectors/approvals`,
          { params: { status_filter: 'pending' } },
        )
        .then((r) => r.data),
    refetchInterval: 15000,
  })
  const approvals = data?.approvals || []
  const decide = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) =>
      api
        .post(`/workspaces/${wsId}/connectors/approvals/${id}/${approve ? 'approve' : 'reject'}`)
        .then((r) => r.data),
    onSuccess: (_data, { approve }) => {
      qc.invalidateQueries({ queryKey: keys.connectorApprovals(wsId) })
      toast.success(
        approve ? 'Write approved and run' : 'Write rejected',
        approve ? 'The exact approved params ran once.' : 'Nothing ran.',
      )
    },
    onError: (err: unknown) =>
      toast.error('Could not decide', apiErrorDetail(err)),
  })
  if (!approvals.length) return null
  return (
    <div className="glass-panel p-5 space-y-3" data-testid="connector-approvals">
      <h3 className="font-medium">Write approvals waiting</h3>
      <p className="text-sm text-surface-400">
        These connector writes were requested over the API and parked. Review
        the exact params before approving. Requests expire after 24 hours.
      </p>
      {approvals.map((approval) => (
        <div key={approval.id} className="rounded-xl bg-surface-800/50 p-3 space-y-2">
          <p className="text-sm font-medium">
            {approval.connector_id || 'connector'} · {approval.action_name}
          </p>
          <pre className="text-xs font-mono whitespace-pre-wrap text-surface-300">
            {JSON.stringify(approval.params || {}, null, 2)}
          </pre>
          <div className="flex gap-2">
            <button
              type="button"
              className="btn-primary text-sm py-1.5 px-3"
              disabled={decide.isPending}
              onClick={() => decide.mutate({ id: approval.id, approve: true })}
              data-testid={`approve-write-${approval.id}`}
            >
              Approve and run
            </button>
            <button
              type="button"
              className="btn-secondary text-sm py-1.5 px-3 text-red-400"
              disabled={decide.isPending}
              onClick={() => decide.mutate({ id: approval.id, approve: false })}
              data-testid={`reject-write-${approval.id}`}
            >
              Reject
            </button>
          </div>
        </div>
      ))}
    </div>
  )
}

export default function Connectors() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Connectors" description="Select a workspace to view connectors" wsId={wsId}>
      {(wsId) => <ConnectorsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function connectorIcon(connector: Connector) {
  const key = `${connector.id} ${connector.category || ''}`.toLowerCase()
  if (key.includes('github') || key.includes('code') || key.includes('developer')) return CodeIcon
  if (key.includes('slack') || key.includes('discord') || key.includes('telegram') || key.includes('chat')) return MessageSquareIcon
  if (key.includes('gmail') || key.includes('mail') || key.includes('email')) return MailIcon
  if (key.includes('postgres') || key.includes('database') || key.includes('data')) return DatabaseIcon
  if (key.includes('http') || key.includes('web')) return GlobeIcon
  if (key.includes('notion') || key.includes('docs')) return ServerIcon
  return LinkIcon
}

function ConnectorsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const isGuest = useIsGuest()
  const { role, canWrite, canAdmin } = useWorkspaceRole(wsId)
  const [search, setSearch] = useState('')
  const [category, setCategory] = useState('all')

  // Connect flow state. Credentials live only in this form state and
  // are cleared on close and on success, never kept around.
  const [connectTarget, setConnectTarget] = useState<Connector | null>(null)
  const [connectionName, setConnectionName] = useState('')
  const [credentials, setCredentials] = useState<Record<string, string>>({})
  const [connectError, setConnectError] = useState<string | null>(null)

  // Try action state: one connection, one action, simple params.
  const [tryTarget, setTryTarget] = useState<{ connector: Connector; connection: ConnectorConnection } | null>(null)
  const [tryActionName, setTryActionName] = useState('')
  const [tryValues, setTryValues] = useState<Record<string, string>>({})
  const [tryResult, setTryResult] = useState<{ ok: boolean; data?: unknown; error?: string } | null>(null)

  const [testResults, setTestResults] = useState<Record<string, { ok: boolean; detail: string }>>({})

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.connectors(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/connectors`).then((r) => r.data),
    // A stale demo workspace id can 404 the first fetch before the shell
    // heals the selection. Always refetch on mount so that error does
    // not stick as a permanent load failure.
    refetchOnMount: 'always',
    staleTime: 0,
  })
  const connectors: Connector[] = useMemo(() => {
    const list = Array.isArray(data) ? data : data?.connectors
    return Array.isArray(list) ? list : []
  }, [data])

  const categories = useMemo(
    () => Array.from(new Set(connectors.map((c) => c.category).filter(Boolean) as string[])).sort(),
    [connectors],
  )

  const filtered = connectors.filter((connector) => {
    if (category !== 'all' && connector.category !== category) return false
    const term = search.trim().toLowerCase()
    if (!term) return true
    const haystack = [
      connector.name,
      connector.description || '',
      connector.category || '',
      ...(connector.actions || []).map((a) => a.name),
    ].join(' ').toLowerCase()
    return haystack.includes(term)
  })

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: keys.connectors(wsId) })
    // Connector actions are tools: connect/disconnect changes the
    // tools list, agent bindings and dashboard counts too.
    qc.invalidateQueries({ queryKey: keys.tools(wsId) })
    qc.invalidateQueries({ queryKey: keys.agents(wsId) })
    qc.invalidateQueries({ queryKey: keys.dashboardStats(wsId) })
  }

  const closeConnect = () => {
    setConnectTarget(null)
    setConnectionName('')
    setCredentials({})
    setConnectError(null)
  }

  const { mutate: connect, isPending: connecting } = useMutation({
    mutationFn: (payload: { connectorId: string; name?: string; credentials: Record<string, string> }) =>
      api.post(`/workspaces/${wsId}/connectors/${encodeURIComponent(payload.connectorId)}/connect`, {
        ...(payload.name ? { name: payload.name } : {}),
        credentials: payload.credentials,
      }).then((r) => r.data),
    onSuccess: () => {
      invalidate()
      const name = connectTarget?.name || 'Connector'
      closeConnect()
      toast.success(`${name} connected`, 'Test the connection or try an action from its card.')
    },
    onError: (e: unknown) => {
      setConnectError(apiErrorDetail(e) || 'Could not connect. Check the values and try again.')
    },
  })

  const submitConnect = () => {
    if (!connectTarget) return
    const fields = connectTarget.auth_fields || []
    const missing = fields.filter((f) => f.required && !(credentials[f.key] || '').trim())
    if (missing.length > 0) {
      setConnectError(`${missing.map((f) => f.label).join(', ')} ${missing.length === 1 ? 'is' : 'are'} required.`)
      return
    }
    const filled: Record<string, string> = {}
    for (const field of fields) {
      const value = (credentials[field.key] || '').trim()
      if (value) filled[field.key] = value
    }
    setConnectError(null)
    connect({
      connectorId: connectTarget.id,
      name: connectionName.trim() || undefined,
      credentials: filled,
    })
  }

  const { mutate: disconnect } = useMutation({
    mutationFn: (connectionId: string) =>
      api.delete(`/workspaces/${wsId}/connectors/connections/${encodeURIComponent(connectionId)}`),
    onSuccess: () => {
      invalidate()
      toast.success('Disconnected', 'Agents in this workspace can no longer use that connection.')
    },
    onError: (e: unknown) => {
      toast.error('Could not disconnect', apiErrorDetail(e) || 'Try again in a moment.')
    },
  })

  const askDisconnect = (connector: Connector, connection: ConnectorConnection) => {
    const label = connection.name || connector.name
    confirm.danger(
      'Disconnect?',
      `Disconnect "${label}"? Agents in this workspace will lose access to ${connector.name} through this connection.`,
      async () => disconnect(connection.id),
      'Yes, disconnect',
    )
  }

  const { mutate: testConnection, isPending: testing, variables: testingId } = useMutation({
    mutationFn: (connectionId: string) =>
      api.post(`/workspaces/${wsId}/connectors/connections/${encodeURIComponent(connectionId)}/test`, {})
        .then((r) => r.data as { ok?: boolean; detail?: string }),
    onSuccess: (result, connectionId) => {
      setTestResults((old) => ({
        ...old,
        [connectionId]: {
          ok: result?.ok === true,
          detail: result?.detail || (result?.ok ? 'Connection works.' : 'Connection test failed.'),
        },
      }))
    },
    onError: (e: unknown, connectionId) => {
      setTestResults((old) => ({
        ...old,
        [connectionId]: { ok: false, detail: apiErrorDetail(e) || 'Connection test failed.' },
      }))
    },
  })

  const openTry = (connector: Connector, connection: ConnectorConnection) => {
    const first = (connector.actions || [])[0]
    setTryTarget({ connector, connection })
    setTryActionName(first?.name || '')
    setTryValues(defaultValues(first))
    setTryResult(null)
  }

  const closeTry = () => {
    setTryTarget(null)
    setTryActionName('')
    setTryValues({})
    setTryResult(null)
  }

  const { mutate: runAction, isPending: running } = useMutation({
    mutationFn: (payload: { connectionId: string; actionName: string; params: Record<string, unknown>; approved?: boolean }) =>
      api.post(
        `/workspaces/${wsId}/connectors/connections/${encodeURIComponent(payload.connectionId)}/actions/${encodeURIComponent(payload.actionName)}`,
        { params: payload.params, approved: payload.approved === true },
      ).then((r) => r.data as { ok?: boolean; result?: unknown; detail?: string }),
    onSuccess: (result) => {
      if (result?.ok === false) {
        setTryResult({ ok: false, error: result.detail || 'The action failed.', data: result.result })
      } else {
        setTryResult({ ok: true, data: result?.result ?? result })
      }
    },
    onError: (e: unknown) => {
      setTryResult({ ok: false, error: apiErrorDetail(e) || 'The action failed. Try again in a moment.' })
    },
  })

  const tryAction = tryTarget?.connector.actions?.find((a) => a.name === tryActionName)
  const tryFields = fieldsFromSchema(tryAction?.params_schema)

  const submitTry = () => {
    if (!tryTarget || !tryAction) return
    const params: Record<string, unknown> = {}
    for (const field of tryFields) {
      const raw = (tryValues[field.name] ?? '').trim()
      if (!raw) {
        if (field.required) {
          setTryResult({ ok: false, error: `"${field.label}" is required.` })
          return
        }
        continue
      }
      if (field.type === 'integer' || field.type === 'number') {
        const num = Number(raw)
        if (Number.isNaN(num)) {
          setTryResult({ ok: false, error: `"${field.label}" must be a number.` })
          return
        }
        params[field.name] = field.type === 'integer' ? Math.trunc(num) : num
      } else if (field.type === 'boolean') {
        params[field.name] = raw === 'true'
      } else if (field.type === 'object' || field.type === 'array') {
        try {
          params[field.name] = JSON.parse(raw)
        } catch {
          setTryResult({ ok: false, error: `"${field.label}" must be valid JSON.` })
          return
        }
      } else {
        params[field.name] = raw
      }
    }
    setTryResult(null)
    const payload = {
      connectionId: tryTarget.connection.id,
      actionName: tryAction.name,
      params,
    }
    if (tryAction.write) {
      // Write actions change things outside AgentOS. Running one
      // directly is admin/owner work: confirming your own request
      // is not approval, so members get the backend refusal with
      // the agent-run path named instead of a fake approval.
      confirm.warning(
        'Run write action?',
        `"${tryAction.name}" can change things in ${tryTarget.connector.name}. ` +
          'Workspace admins and owners run writes directly. Members run them ' +
          'through an agent, where another member approves. Run it with the values you entered?',
        async () => runAction({ ...payload, approved: true }),
        'Yes, run it',
      )
      return
    }
    runAction(payload)
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Connectors"
        subtitle={isError && connectors.length === 0
          ? undefined
          : isLoading
            ? 'Loading connectors...'
            : `${connectors.filter((c) => c.connected).length} of ${connectors.length} connected in this workspace`}
        icon={<LinkIcon size={19} className="text-primary-400" />}
        workspacePicker
      />

      <p className="text-sm text-surface-500 max-w-2xl -mt-2">
        Connect apps your agents can use. Pick one, add your key, then test it or try an action
        right from its card. Read actions only look. Write actions can change things, and they
        are marked.
      </p>

      {isGuest && (
        <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
          Read-only demo catalog. Nothing is connected here, and no credentials are seeded.{' '}
          <Link to="/login?next=/connectors&reason=Connecting+apps+needs+an+account" className="text-primary-400 hover:underline">Sign in</Link>{' '}
          to connect your own apps.
        </p>
      )}
      {!isGuest && <ApprovalsPanel wsId={wsId} />}

      <div className="flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[200px] max-w-sm">
          <SearchIcon size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-surface-500" />
          <input
            type="text"
            placeholder="Search connectors..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input-field pl-9 py-2 text-sm"
            aria-label="Search connectors"
          />
        </div>
        <div className="w-full sm:w-52">
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className="select-field py-2 text-sm"
            aria-label="Filter by category"
          >
            <option value="all">All categories</option>
            {categories.map((c) => (
              <option key={c} value={c}>{c}</option>
            ))}
          </select>
        </div>
      </div>

      {isError && connectors.length > 0 && <StaleBadge onRetry={() => refetch()} />}
      {isLoading ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[1, 2, 3].map((i) => <SkeletonCard key={i} />)}
        </div>
      ) : isError && connectors.length === 0 ? (
        <ListErrorCard title="Could not load connectors" error={error} onRetry={() => refetch()} />
      ) : filtered.length === 0 ? (
        <EmptyState
          icon={<LinkIcon size={24} />}
          title={connectors.length === 0 ? 'No connectors yet' : 'No matching connectors'}
          description={connectors.length === 0
            ? 'No connectors are available in this workspace yet.'
            : 'Nothing matches that search. Try a different word or category.'}
          action={connectors.length > 0 ? (
            <button
              onClick={() => { setSearch(''); setCategory('all') }}
              className="btn-primary"
            >
              Clear search
            </button>
          ) : undefined}
        />
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 items-start">
          {filtered.map((connector) => {
            const connections = connector.connections || []
            const actions = connector.actions || []
            return (
              <div
                key={connector.id}
                className="flex flex-col rounded-2xl bg-gradient-to-b from-surface-800/60 to-surface-800/25 border border-surface-700/25 hover:border-primary-500/25 transition-all duration-200 p-5"
              >
                <div className="flex items-start justify-between gap-3 mb-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-primary-500/20 to-primary-500/15 border border-primary-500/15 flex items-center justify-center flex-shrink-0">
                      {(() => { const Icon = connectorIcon(connector); return <Icon size={18} className="text-primary-400" /> })()}
                    </div>
                    <div className="min-w-0">
                      <p className="font-medium text-sm text-surface-100 truncate">{connector.name}</p>
                      <div className="flex flex-wrap gap-1.5 mt-1">
                        {connector.category && <span className="chip capitalize">{connector.category}</span>}
                        <span className="chip">{authLabel(connector.auth_type)}</span>
                      </div>
                    </div>
                  </div>
                  {connector.connected && (
                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-medium bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex-shrink-0">
                      <CheckIcon size={11} />
                      Connected
                    </span>
                  )}
                </div>

                {connector.description && (
                  <p className="text-xs text-surface-400 leading-relaxed mb-3">{connector.description}</p>
                )}

                <div className="mb-3">
                  <p className="microlabel mb-2">Actions</p>
                  {actions.length === 0 ? (
                    <p className="text-xs text-surface-500">No actions listed yet.</p>
                  ) : (
                    <ul className="space-y-2">
                      {actions.map((action) => (
                        <li key={action.name} className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <span className="text-xs font-mono text-surface-200 break-all">{action.name}</span>
                            {action.write ? (
                              <span className="px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-amber-500/10 text-amber-400 border border-amber-500/20">Write</span>
                            ) : (
                              <span className="px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-surface-800/60 text-surface-400 border border-surface-700/30">Read</span>
                            )}
                          </div>
                          {action.description && (
                            <p className="text-xs text-surface-500 mt-0.5">{action.description}</p>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {connections.length > 0 && (
                  <div className="mb-3 space-y-2">
                    <p className="microlabel">Your connections</p>
                    {connections.map((connection) => {
                      const test = testResults[connection.id]
                      return (
                        <div key={connection.id} className="rounded-xl bg-surface-950/50 border border-surface-700/25 p-3">
                          <div className="flex items-center justify-between gap-2 flex-wrap">
                            <p className="text-sm font-medium text-surface-100 truncate">
                              {connection.name || connector.name}
                            </p>
                            <span className={cn(
                              'px-2 py-0.5 rounded-full text-[10px] font-medium capitalize border',
                              connection.health === 'healthy'
                                ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20'
                                : connection.health === 'error'
                                  ? 'bg-red-500/10 text-red-400 border-red-500/20'
                                  : 'bg-amber-500/10 text-amber-400 border-amber-500/20',
                            )}>
                              {connection.health === 'healthy' ? 'Healthy'
                                : connection.health === 'error' ? 'Needs reconnect'
                                : connection.health === 'stale' ? 'Stale, test again'
                                : 'Not tested yet'}
                            </span>
                          </div>
                          {formatDate(connection.created_at) && (
                            <p className="text-xs text-surface-500 mt-0.5">Connected {formatDate(connection.created_at)}</p>
                          )}
                          <p className="text-xs text-surface-500 mt-0.5">
                            {connection.last_tested_at
                              ? `Last checked ${formatDate(connection.last_tested_at)}`
                              : 'Never checked. Test the connection to verify it works.'}
                          </p>
                          {connection.last_error && (
                            <p className="text-xs text-red-400 mt-1">{connection.last_error}</p>
                          )}
                          {test && (
                            <p
                              role="status"
                              className={cn(
                                'flex items-start gap-1.5 text-xs mt-2',
                                test.ok ? 'text-emerald-400' : 'text-red-400',
                              )}
                            >
                              {test.ok
                                ? <CheckCircleIcon size={14} className="flex-shrink-0 mt-px" />
                                : <XCircleIcon size={14} className="flex-shrink-0 mt-px" />}
                              <span>{test.detail}</span>
                            </p>
                          )}
                          {canWrite && (
                            <div className="flex flex-wrap gap-2 mt-3">
                              <button
                                onClick={() => testConnection(connection.id)}
                                disabled={testing && testingId === connection.id}
                                className="btn-secondary text-xs"
                              >
                                {testing && testingId === connection.id ? 'Testing...' : 'Test connection'}
                              </button>
                              <button
                                onClick={() => openTry(connector, connection)}
                                disabled={actions.length === 0}
                                className="btn-secondary text-xs flex items-center gap-1.5"
                              >
                                <PlayIcon size={12} />
                                Try action
                              </button>
                              {canAdmin && (
                              <button
                                onClick={() => askDisconnect(connector, connection)}
                                className="btn-secondary text-xs flex items-center gap-1.5"
                              >
                                <Trash2Icon size={12} />
                                Disconnect
                              </button>
                              )}
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                )}

                <div className="mt-auto pt-1">
                  {isGuest ? (
                    <Link
                      to="/login?next=/connectors&reason=Connecting+apps+needs+an+account"
                      className="btn-primary w-full flex items-center justify-center gap-2 text-xs py-2"
                      title="Connecting apps needs an account"
                    >
                      <PlusIcon size={13} />
                      Sign in to connect
                    </Link>
                  ) : canAdmin ? (
                    <button
                      onClick={() => { setConnectTarget(connector); setConnectError(null) }}
                      className="btn-primary w-full flex items-center justify-center gap-2 text-xs py-2"
                    >
                      <PlusIcon size={13} />
                      {connections.length > 0 ? 'Connect another' : `Connect ${connector.name}`}
                    </button>
                  ) : role ? (
                    <p className="text-xs text-surface-500">
                      You can look around here. Connecting needs a workspace admin role.
                    </p>
                  ) : null}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {connectTarget && (
        <CreateModal
          title={`Connect ${connectTarget.name}`}
          subtitle={connectTarget.description}
          onClose={closeConnect}
          wide
          testId="connect-connector-modal"
        >
          <form
            onSubmit={(e) => { e.preventDefault(); submitConnect() }}
            className="space-y-4"
          >
            {(connectTarget.auth_fields || []).length === 0 && (
              <p className="text-sm text-surface-400">
                This connector needs no key. Connect it, then test it or try an action.
              </p>
            )}
            <div>
              <label htmlFor="connector-connection-name" className="block text-sm font-medium text-surface-300 mb-1.5">
                Connection name (optional)
              </label>
              <input
                id="connector-connection-name"
                type="text"
                value={connectionName}
                onChange={(e) => setConnectionName(e.target.value)}
                className="input-field"
                placeholder={`My ${connectTarget.name}`}
                autoComplete="off"
              />
              <p className="text-xs text-surface-500 mt-1">A label for you, like Work or Personal.</p>
            </div>
            {(connectTarget.auth_fields || []).map((field) => {
              const secret = isSecretField(field)
              return (
                <div key={field.key}>
                  <label htmlFor={`connector-auth-${field.key}`} className="block text-sm font-medium text-surface-300 mb-1.5">
                    {field.label}{field.required ? ' *' : ''}
                  </label>
                  <input
                    id={`connector-auth-${field.key}`}
                    type={secret ? 'password' : field.type === 'email' ? 'email' : field.type === 'url' ? 'url' : 'text'}
                    value={credentials[field.key] || ''}
                    onChange={(e) => setCredentials({ ...credentials, [field.key]: e.target.value })}
                    className="input-field"
                    placeholder={secret ? 'Paste it here' : `Enter ${field.label.toLowerCase()}`}
                    autoComplete={secret ? 'new-password' : 'off'}
                  />
                  {field.help && <p className="text-xs text-surface-500 mt-1">{field.help}</p>}
                </div>
              )
            })}
            {connectError && (
              <p role="alert" className="text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-xl px-3 py-2">
                {connectError}
              </p>
            )}
            <div className="flex gap-3 pt-1">
              <button type="button" onClick={closeConnect} className="btn-secondary" disabled={connecting}>
                Cancel
              </button>
              <button type="submit" className="btn-primary" disabled={connecting}>
                {connecting ? 'Connecting...' : 'Connect'}
              </button>
            </div>
          </form>
        </CreateModal>
      )}

      {tryTarget && (
        <CreateModal
          title={`Try an action on ${tryTarget.connector.name}`}
          subtitle={`Using ${tryTarget.connection.name || tryTarget.connector.name}. Pick an action, fill the fields, run it.`}
          onClose={closeTry}
          wide
          testId="try-connector-action-modal"
        >
          <form
            onSubmit={(e) => { e.preventDefault(); submitTry() }}
            className="space-y-4"
          >
            <div>
              <label htmlFor="connector-action" className="block text-sm font-medium text-surface-300 mb-1.5">
                Action
              </label>
              <select
                id="connector-action"
                value={tryActionName}
                onChange={(e) => {
                  const next = (tryTarget.connector.actions || []).find((a) => a.name === e.target.value)
                  setTryActionName(e.target.value)
                  setTryValues(defaultValues(next))
                  setTryResult(null)
                }}
                className="select-field"
              >
                {(tryTarget.connector.actions || []).map((action) => (
                  <option key={action.name} value={action.name}>
                    {action.name}{action.write ? ' (write)' : ' (read)'}
                  </option>
                ))}
              </select>
              {tryAction?.description && (
                <p className="text-xs text-surface-500 mt-1">{tryAction.description}</p>
              )}
            </div>

            {tryAction?.write && (
              <p className="text-sm text-amber-300 bg-amber-500/10 border border-amber-500/25 rounded-xl px-3 py-2">
                Write action. Running this can change data in {tryTarget.connector.name}.
              </p>
            )}

            {tryFields.length === 0 ? (
              <p className="text-sm text-surface-400">This action takes no inputs. Run it as-is.</p>
            ) : tryFields.map((field) => (
              <div key={field.name}>
                <label htmlFor={`connector-param-${field.name}`} className="block text-sm font-medium text-surface-300 mb-1.5">
                  {field.label}{field.required ? ' *' : ''}
                </label>
                {field.enumValues.length > 0 ? (
                  <select
                    id={`connector-param-${field.name}`}
                    value={tryValues[field.name] ?? ''}
                    onChange={(e) => setTryValues({ ...tryValues, [field.name]: e.target.value })}
                    className="select-field"
                  >
                    <option value="">Pick one</option>
                    {field.enumValues.map((value) => (
                      <option key={value} value={value}>{value}</option>
                    ))}
                  </select>
                ) : field.type === 'boolean' ? (
                  <select
                    id={`connector-param-${field.name}`}
                    value={tryValues[field.name] ?? ''}
                    onChange={(e) => setTryValues({ ...tryValues, [field.name]: e.target.value })}
                    className="select-field"
                  >
                    <option value="">Pick one</option>
                    <option value="true">true</option>
                    <option value="false">false</option>
                  </select>
                ) : field.type === 'object' || field.type === 'array' ? (
                  <textarea
                    id={`connector-param-${field.name}`}
                    value={tryValues[field.name] ?? ''}
                    onChange={(e) => setTryValues({ ...tryValues, [field.name]: e.target.value })}
                    rows={2}
                    className="input-field font-mono text-sm min-h-[60px] resize-none"
                    placeholder={field.type === 'array' ? '["a", "b"]' : '{"key": "value"}'}
                  />
                ) : (
                  <input
                    id={`connector-param-${field.name}`}
                    type={field.type === 'integer' || field.type === 'number' ? 'number' : 'text'}
                    value={tryValues[field.name] ?? ''}
                    onChange={(e) => setTryValues({ ...tryValues, [field.name]: e.target.value })}
                    className="input-field"
                    placeholder={field.type === 'integer' || field.type === 'number' ? '0' : `Enter ${field.label.toLowerCase()}`}
                    autoComplete="off"
                  />
                )}
                {field.description && (
                  <p className="text-xs text-surface-500 mt-1">{field.description}</p>
                )}
              </div>
            ))}

            {tryResult && !tryResult.ok && (
              <p role="alert" className="text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-xl px-3 py-2">
                {tryResult.error}
              </p>
            )}
            {tryResult?.data !== undefined && (
              <div>
                <p className="microlabel mb-2">Result</p>
                <pre className="text-xs font-mono bg-surface-800/50 border border-surface-700/25 p-3 rounded-xl overflow-auto max-h-60 whitespace-pre-wrap break-words">
                  {JSON.stringify(tryResult.data, null, 2)}
                </pre>
              </div>
            )}

            <div className="flex gap-3 pt-1">
              <button type="button" onClick={closeTry} className="btn-secondary" disabled={running}>
                Close
              </button>
              <button type="submit" className="btn-primary flex items-center justify-center gap-2" disabled={running || !tryAction}>
                <PlayIcon size={13} />
                {running ? 'Running...' : 'Run action'}
              </button>
            </div>
          </form>
        </CreateModal>
      )}
    </div>
  )
}

function defaultValues(action: ConnectorAction | undefined): Record<string, string> {
  const values: Record<string, string> = {}
  for (const field of fieldsFromSchema(action?.params_schema)) {
    if (field.defaultValue) values[field.name] = field.defaultValue
  }
  return values
}
