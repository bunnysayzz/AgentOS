import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { GlobeIcon, PlusIcon, SearchIcon, Trash2Icon, WrenchIcon, ChevronRightIcon, ArrowLeftIcon, CpuIcon } from '@/components/Icons'
import api from '@/services/api'
import { fetchMcpTools, fetchPublicTools, fetchTools } from '@/services/graphql'
import { useIsGuest } from '@/utils/guest'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { truncateAtWord } from '@/utils/truncate'
import PageHeader from '@/components/PageHeader'
import ItemIcon from '@/components/ItemIcon'
import EmptyState from '@/components/EmptyState'
import { SkeletonCard } from '@/components/Skeleton'
import { ListErrorCard, StaleBadge, UpdatingBadge } from '@/components/StaleBadge'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import TabBar, { type TabItem } from '@/components/TabBar'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import ToolForm, { type ToolFormPayload, type ToolRow } from '@/components/ToolForm'
import FunctionDesignPanel, { DesignBadge, type FunctionDesignReport } from '@/components/FunctionDesign'
import { keys } from '@/api/keys'
import { deletedWithUndo } from '@/utils/trash'
import { apiErrorMessage } from '@/types/api'
import { apiErrorDetail } from '@/utils/apiError'

interface Tool {
  id: string; name: string; slug: string; description?: string; tool_type: string; source?: string | null
  schema_definition?: Record<string, unknown> | null
  parameters?: Record<string, unknown> | null
  auth_type?: string
  has_auth_config?: boolean
  config_status?: string
  config_hint?: string | null
  is_active?: boolean
  retry_config?: Record<string, unknown> | null
  tags?: string[] | null
  design?: FunctionDesignReport | null
  config?: Record<string, unknown>; created_at: string
}

interface McpTool {
  id: string; name: string; slug: string; description?: string; tool_type: string
  server_id: string; server_name: string
  schema_definition?: Record<string, unknown> | null
  design?: FunctionDesignReport | null
}

// MCP rows from GET /workspaces/{id}/mcp-tools, normalized to the
// registered-tool shape so the detail view and Test run work the same.
function mcpToolToRow(m: McpTool): Tool {
  return {
    id: m.id, name: m.name, slug: m.slug, description: m.description,
    tool_type: 'mcp', source: m.server_name, is_active: true, created_at: '',
    schema_definition: m.schema_definition ?? null,
    design: m.design ?? null,
  }
}

// The test-run form is built from the tool's own input schema: one
// field per schema property, typed. No hand-written JSON.
function testFieldsFromSchema(schema: Record<string, unknown> | null | undefined): { name: string; type: string; required: boolean; description: string }[] {
  if (!schema || typeof schema !== 'object') return []
  const params = (schema as Record<string, unknown>).parameters as Record<string, unknown> | undefined
  const top = params && typeof params === 'object' ? params : schema
  const props = (top.properties as Record<string, Record<string, unknown>> | undefined) || {}
  const required = new Set(((top.required as string[] | undefined) || []) as string[])
  return Object.entries(props).map(([name, prop]) => ({
    name,
    type: typeof prop.type === 'string' ? prop.type : 'string',
    required: required.has(name),
    description: typeof prop.description === 'string' ? prop.description : '',
  }))
}

// Readable one-line summary of a test run (#495): the raw JSON stays
// available collapsed below it, not as the only answer.
export function summarizeTestResult(data: unknown): string {
  const d = (data ?? {}) as Record<string, unknown>
  const result = (d.result ?? {}) as Record<string, unknown>
  const parts = ['Test run succeeded']
  if (typeof d.duration_ms === 'number') parts.push(`in ${d.duration_ms} ms`)
  if (typeof d.attempts === 'number' && d.attempts > 1) parts.push(`after ${d.attempts} attempts`)
  const payload = result.data ?? result.output ?? result.text ?? result.message
  if (typeof payload === 'string' && payload) {
    parts.push(payload.length > 120 ? `${payload.slice(0, 117)}...` : payload)
  } else if (payload !== undefined && payload !== null) {
    const text = JSON.stringify(payload)
    if (text) parts.push(text.length > 120 ? `${text.slice(0, 117)}...` : text)
  } else if (typeof result.status_code === 'number') {
    parts.push(`HTTP ${result.status_code}`)
  }
  return parts.join(' · ')
}

const TOOL_TABS: TabItem<'workspace' | 'public'>[] = [
  { id: 'workspace', label: 'Workspace' },
  { id: 'public', label: 'Public', icon: GlobeIcon },
]

// One icon per tool, by type first (webhook, http, mcp, builtin,
// function, database...) then category keywords in the name, so two
// tools of different kinds never share a tile glyph.
function toolTypeIcon(tool: { name: string; tool_type: string; description?: string }, size = 18) {
  return (
    <ItemIcon
      kind="tool"
      name={tool.name}
      category={tool.tool_type}
      description={tool.description}
      size={size}
      className="text-amber-400"
    />
  )
}

export default function Tools() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Tools" description="Select a workspace to view tools" wsId={wsId}>
      {(wsId) => <ToolsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function ToolsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const isGuest = useIsGuest()
  const { canWrite, canAdmin } = useWorkspaceRole(wsId)
  const [searchParams, setSearchParams] = useSearchParams()
  // ?new=1 (dashboard CTA) opens the create form directly.
  useEffect(() => {
    if (searchParams.get('new') === '1') {
      setShowCreate(true)
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Entry point only - run once on mount.
  }, [])

  const [tab, setTab] = useState<'workspace' | 'public'>('workspace')
  const [detailId, setDetailId] = useState<string | null>(null)
  const [search, setSearch] = useState('')
  const [typeFilter, setTypeFilter] = useState('all')
  const [showDisabled, setShowDisabled] = useState(false)
  const [editing, setEditing] = useState<ToolRow | null>(null)

  // ── Test run: execute a tool right where it is defined ──
  // Arguments come from the tool's own input schema, one field per
  // property. No JSON to type by hand.
  const [testValues, setTestValues] = useState<Record<string, string>>({})
  const [testResult, setTestResult] = useState<{ ok: boolean; data?: unknown; error?: string } | null>(null)
  useEffect(() => { setTestResult(null); setTestValues({}) }, [detailId])
  const { mutate: runTest, isPending: testing } = useMutation({
    mutationFn: (args: Record<string, unknown>) =>
      api.post(`/workspaces/${wsId}/tools/${detailId}/execute`, { args }).then((r) => r.data),
    onSuccess: (data) => {
      // A tool that ran and failed answers 200 with ok:false and the
      // reason inside result.error. Show that reason as plain text,
      // not a raw JSON dump the user has to parse (#462).
      const result = (data as { result?: { error?: unknown } } | null)?.result
      if (data && typeof data === 'object' && (data as { ok?: unknown }).ok === false) {
        setTestResult({
          ok: false,
          error: typeof result?.error === 'string' && result.error
            ? result.error
            : 'The tool ran and reported a failure with no reason.',
        })
        return
      }
      setTestResult({ ok: true, data })
    },
    // apiErrorDetail, not apiErrorMessage: the named sandbox refusal
    // is over 200 characters, and the display-safety length cap in
    // apiErrorMessage replaced it with a generic "Test run failed"
    // (#462). The server detail here is our own plain wording.
    onError: (e: unknown) => setTestResult({
      ok: false,
      error: apiErrorDetail(e) || 'Test run failed. The server sent no reason.',
    }),
  })
  const runTestClick = (fields: { name: string; type: string; required: boolean }[]) => {
    const args: Record<string, unknown> = {}
    for (const f of fields) {
      const raw = (testValues[f.name] ?? '').trim()
      if (!raw) {
        if (f.required) {
          setTestResult({ ok: false, error: `"${f.name}" is required.` })
          return
        }
        continue
      }
      if (f.type === 'integer' || f.type === 'number') {
        const num = Number(raw)
        if (Number.isNaN(num)) {
          setTestResult({ ok: false, error: `"${f.name}" must be a number.` })
          return
        }
        args[f.name] = f.type === 'integer' ? Math.trunc(num) : num
      } else if (f.type === 'boolean') {
        args[f.name] = raw === 'true'
      } else if (f.type === 'object' || f.type === 'array') {
        try {
          args[f.name] = JSON.parse(raw)
        } catch {
          setTestResult({ ok: false, error: `"${f.name}" must be valid JSON.` })
          return
        }
      } else {
        args[f.name] = raw
      }
    }
    runTest(args)
  }

  // All three lists load in parallel on open, not gated by the active
  // tab: the tab-gated version made the first switch to Public (and
  // back) sit on a skeleton for a full round trip. Tab switches now
  // render from cache. The show-disabled toggle deliberately does
  // NOT keep previous data (#438): placeholder rows made the list
  // and count read as the old filter until a search forced a
  // rerender, so a disabled tool looked missing with the toggle on.
  const { data: workspaceTools, isLoading: wsLoading, isFetching: wsFetching, isError: wsError, error: wsQueryError, refetch: refetchWorkspace } = useQuery({
    queryKey: keys.tools(wsId, showDisabled),
    queryFn: () => fetchTools({ workspaceId: wsId, includeInactive: true }),
    enabled: !!wsId,
  })

  const { data: publicTools, isLoading: pubLoading, isError: pubError, error: pubQueryError, refetch: refetchPublic } = useQuery({
    queryKey: keys.publicToolsList(showDisabled),
    queryFn: () => fetchPublicTools(true),
  })

  // ── MCP tools: tools from the workspace's enabled MCP servers.
  // They live in their own section below, and share the detail view
  // and Test run with registered tools. Managed on the MCP page.
  const { data: mcpToolsData } = useQuery({
    queryKey: keys.mcpTools(wsId),
    queryFn: () => fetchMcpTools({ workspaceId: wsId }),
    enabled: !!wsId,
  })
  const mcpTools: McpTool[] = tab === 'workspace'
    ? (Array.isArray(mcpToolsData) ? mcpToolsData : [])
    : []

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: ToolFormPayload) => api.post(`/workspaces/${wsId}/tools`, d).then((r) => r.data),
    onSuccess: (created, d) => {
      // The list must show the new tool at once, not when the refetch
      // happens to land: same pattern as the workspace create (#218).
      // The invalidate below still refetches so the server stays the
      // source of truth.
      if (created?.id) {
        const row: Tool = {
          id: String(created.id),
          name: String(created.name ?? d.name),
          slug: String(created.slug ?? d.slug ?? ''),
          description: (created.description as string | undefined) ?? d.description,
          tool_type: String(created.tool_type ?? d.tool_type ?? ''),
          source: (created.source as string | null | undefined) ?? d.source,
          is_active: (created.is_active as boolean | undefined) ?? true,
          created_at: typeof created.created_at === 'string' ? created.created_at : new Date().toISOString(),
        }
        qc.setQueryData<Tool[]>(keys.tools(wsId, showDisabled), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((t) => t.id === row.id) ? list : [...list, row]
        })
      }
      qc.invalidateQueries({ queryKey: keys.tools(wsId) }); qc.invalidateQueries({ queryKey: keys.publicToolsList() }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); qc.invalidateQueries({ queryKey: keys.connectors(wsId) }); qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      setShowCreate(false)
      if (created?.id) setDetailId(created.id)
      toast.success('Tool created', 'It is ready to test below, then bind it to an agent.')
    },
    onError: (e: unknown) => toast.error('Could not create tool', apiErrorMessage(e, 'Unknown error')),
  })

  const { mutate: update, isPending: updating } = useMutation({
    mutationFn: ({ id, d }: { id: string; d: ToolFormPayload }) => api.patch(`/tools/${id}`, d).then((r) => r.data),
    onSuccess: (updated, vars) => {
      // Replace the cached row from the response before closing, so
      // the list and detail never show pre-edit values while the
      // refetch is in flight (#455).
      if (updated && typeof updated === 'object') {
        qc.setQueryData<Tool[]>(keys.tools(wsId, showDisabled), (old) =>
          Array.isArray(old)
            ? old.map((t) => (t.id === vars.id ? { ...t, ...updated, id: t.id } : t))
            : old,
        )
      }
      qc.invalidateQueries({ queryKey: keys.tools(wsId) }); qc.invalidateQueries({ queryKey: keys.publicToolsList() }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); qc.invalidateQueries({ queryKey: keys.connectors(wsId) }); qc.invalidateQueries({ queryKey: keys.agents(wsId) })
      setEditing(null)
      toast.success('Tool updated', 'Agents bound to it pick up the new version on their next run.')
    },
    onError: (e: unknown) => toast.error('Could not update tool', apiErrorMessage(e, 'Unknown error')),
  })

  const { mutate: toggleActive } = useMutation({
    mutationFn: ({ id, active }: { id: string; active: boolean }) => api.patch(`/tools/${id}`, { is_active: active }).then((r) => r.data),
    // Optimistic flip: the toggle changes at once, rolls back on
    // failure. The invalidate still refetches so the server wins.
    onMutate: async ({ id, active }) => {
      await qc.cancelQueries({ queryKey: keys.tools(wsId) })
      const previous = qc.getQueryData<Tool[]>(keys.tools(wsId, showDisabled))
      qc.setQueryData<Tool[]>(keys.tools(wsId, showDisabled), (old) =>
        Array.isArray(old) ? old.map((t) => (t.id === id ? { ...t, is_active: active } : t)) : old,
      )
      return { previous }
    },
    onError: (e: unknown, _vars, context) => {
      if (context?.previous) qc.setQueryData(keys.tools(wsId, showDisabled), context.previous)
      toast.error('Could not change tool', apiErrorMessage(e, 'Unknown error'))
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.tools(wsId) }); qc.invalidateQueries({ queryKey: keys.publicToolsList() }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); qc.invalidateQueries({ queryKey: keys.connectors(wsId) }); qc.invalidateQueries({ queryKey: keys.agents(wsId) })
    },
    onSuccess: (_data, vars) => {
      toast.success(vars.active ? 'Tool enabled' : 'Tool disabled', vars.active ? 'Agents can use it again.' : 'Agents can no longer use it. Turn on "Show disabled" to bring it back.')
    },
  })

  const { mutate: removeTool } = useMutation({
    mutationFn: (toolId: string) => api.delete(`/tools/${toolId}`),
    // Optimistic delete: the row leaves the list at once, comes back
    // if the delete fails.
    onMutate: async (toolId) => {
      await qc.cancelQueries({ queryKey: keys.tools(wsId) })
      const previous = qc.getQueryData<Tool[]>(keys.tools(wsId, showDisabled))
      qc.setQueryData<Tool[]>(keys.tools(wsId, showDisabled), (old) =>
        Array.isArray(old) ? old.filter((t) => t.id !== toolId) : old,
      )
      return { previous }
    },
    onError: (_e, _vars, context) => {
      if (context?.previous) qc.setQueryData(keys.tools(wsId, showDisabled), context.previous)
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.tools(wsId) }); qc.invalidateQueries({ queryKey: keys.publicToolsList() }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); qc.invalidateQueries({ queryKey: keys.connectors(wsId) }); qc.invalidateQueries({ queryKey: keys.agents(wsId) })
    },
    onSuccess: (_data, toolId) => {
      if (tab === 'workspace') {
        deletedWithUndo({
          workspaceId: wsId, type: 'tool', id: toolId,
          title: 'Tool moved to trash',
          message: 'Restore it from Trash any time. Agent bindings were removed, so bind it again after a restore.',
          onRestored: () => {
            qc.invalidateQueries({ queryKey: keys.tools(wsId) })
            qc.invalidateQueries({ queryKey: keys.trash(wsId) })
          },
        })
      } else {
        toast.success('Tool deleted', 'The tool has been removed.')
      }
    },
  })

  const { mutate: duplicateTool, isPending: duplicating } = useMutation({
    mutationFn: (toolId: string) =>
      api.post(`/workspaces/${wsId}/tools/${toolId}/duplicate`).then((r) => r.data),
    onSuccess: (created) => {
      if (created?.id) {
        // Both cache entries: the copy lands disabled, so the
        // detail opens under show-disabled while the click came
        // from whichever entry was on screen.
        for (const variant of [false, true]) {
          qc.setQueryData<Tool[]>(keys.tools(wsId, variant), (old) => {
            const list = Array.isArray(old) ? old : []
            return list.some((t) => t.id === created.id) ? list : [...list, created as Tool]
          })
        }
      }
      qc.invalidateQueries({ queryKey: keys.tools(wsId) }); qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      toast.success('Tool duplicated', `"${created?.name ?? 'Copy'}" landed disabled in this workspace. Secrets were not copied, wire it up and enable it when ready.`)
      if (created?.id) { setTab('workspace'); setShowDisabled(true); setDetailId(String(created.id)) }
    },
    onError: (e: unknown) => toast.error('Could not duplicate tool', apiErrorMessage(e, 'Unknown error')),
  })

  const rawTools: Tool[] = tab === 'workspace'
    ? (Array.isArray(workspaceTools) ? workspaceTools : [])
    : (Array.isArray(publicTools) ? publicTools : [])
  // Disabled tools stay fetchable so their detail opens and can
  // re-enable them (#452); the list hides them unless toggled on.
  const allTools: Tool[] = showDisabled ? rawTools : rawTools.filter((t) => t.is_active !== false)

  // Every type the backend can store (ToolType in
  // backend/app/core/enums.py), not just the types of the active
  // tools on screen: deriving the options from active rows hid
  // python (and custom/webhook/connector) whenever the only tool of
  // that kind was disabled, so the filter offered builtin/http only
  // while Python tools existed (#523). Present types outside the
  // enum still show, so a new backend type is never unfilterable.
  const toolTypes = Array.from(new Set([
    'builtin', 'connector', 'custom', 'http', 'mcp', 'python', 'webhook',
    ...rawTools.map((t) => t.tool_type),
    ...(tab === 'workspace' ? mcpTools.map(() => 'mcp') : []),
  ].filter(Boolean))).sort()
  // An explicit type filter searches every fetched tool, disabled
  // included (they render labelled disabled): filtering to python
  // must find the Python tool even while it is switched off. The
  // unfiltered list still hides disabled tools unless toggled on.
  const filtered = (typeFilter === 'all' ? allTools : rawTools).filter((t) =>
    (typeFilter === 'all' || t.tool_type === typeFilter) &&
    (!search || t.name.toLowerCase().includes(search.toLowerCase()) ||
    t.slug.toLowerCase().includes(search.toLowerCase()) ||
    t.tool_type.toLowerCase().includes(search.toLowerCase()) ||
    (t.description || '').toLowerCase().includes(search.toLowerCase()) ||
    (t.tags || []).some((tag) => tag.toLowerCase().includes(search.toLowerCase())))
  )
  const filteredMcp = mcpTools.filter((t) =>
    (typeFilter === 'all' || typeFilter === 'mcp') &&
    (!search || t.name.toLowerCase().includes(search.toLowerCase()) ||
    t.slug.toLowerCase().includes(search.toLowerCase()) ||
    t.server_name.toLowerCase().includes(search.toLowerCase()))
  )
  const isLoading = tab === 'workspace' ? wsLoading : pubLoading
  const isError = tab === 'workspace' ? wsError : pubError
  const listError = tab === 'workspace' ? wsQueryError : pubQueryError
  const refetchList = tab === 'workspace' ? refetchWorkspace : refetchPublic
  const shownCount = filtered.length + filteredMcp.length


  // ── Detail View ──
  if (detailId) {
    const isMcpTool = detailId.startsWith('mcp:')
    const tool = rawTools.find((t) => t.id === detailId)
      ?? (isMcpTool ? mcpTools.map(mcpToolToRow).find((t) => t.id === detailId) : undefined)
    if (!tool) return <div className="space-y-4"><button onClick={() => setDetailId(null)} className="text-primary-400">&larr; Back</button><p>Not found</p></div>
    return (
      <div className="space-y-6">
        <button onClick={() => setDetailId(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200">
          <ArrowLeftIcon size={14} />Back to tools
        </button>
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-4">
            <div className="w-12 h-12 rounded-xl bg-surface-800 border border-surface-700/50 flex items-center justify-center">
              {toolTypeIcon(tool, 24)}
            </div>
            <div>
              <h1 className="text-2xl font-bold">{tool.name}</h1>
              <p className="text-surface-400 text-sm mt-1">/{tool.slug}</p>
              {tool.is_active === false && <p className="text-xs text-amber-400 mt-1">Disabled. Agents cannot use this tool.</p>}
              {tool.config_status === 'not_configured' && <p className="text-xs text-amber-400 mt-1">Not configured{tool.config_hint ? `: ${tool.config_hint}` : ''}</p>}
            </div>
          </div>
          <div className="flex items-center gap-2">
            <span className="chip">{tool.tool_type}</span>
            {tool.config_status === 'not_configured' && <span className="chip text-amber-400" title={tool.config_hint ?? undefined}>Not configured</span>}
            {canAdmin && !isGuest && !isMcpTool && tool.tool_type !== 'connector' && (
              <button onClick={() => duplicateTool(tool.id)} disabled={duplicating} className="btn-secondary text-sm">Duplicate</button>
            )}
            {isMcpTool && <span className="chip">MCP server: {tool.source}</span>}
            {tab === 'workspace' && canAdmin && !isMcpTool && (
              <>
                <button onClick={() => setEditing(tool)} className="btn-secondary text-sm">Edit</button>
                <button
                  onClick={() => toggleActive({ id: tool.id, active: tool.is_active === false })}
                  className="btn-secondary text-sm"
                >
                  {tool.is_active === false ? 'Enable' : 'Disable'}
                </button>
                <button
                  onClick={() => confirm.danger('Delete Tool?', `Delete "${tool.name}"? Workspace tools move to Trash and can be restored there. Agent bindings are removed either way.`, async () => { removeTool(tool.id); setDetailId(null) })}
                  className="btn-secondary text-sm text-red-400 hover:text-red-300 flex items-center gap-1.5"
                  data-testid="tool-delete-detail"
                >
                  <Trash2Icon size={14} /> Delete
                </button>
              </>
            )}
          </div>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div className="card md:col-span-2">
            <p className="text-xs text-surface-500 mb-1">Description</p>
            <p className="text-sm">{tool.description || 'No description'}</p>
          </div>
          <div className="card">
            <p className="text-xs text-surface-500 mb-1">Type</p>
            <p className="text-sm capitalize font-medium">{tool.tool_type}</p>
            {tool.source && <p className="text-xs text-surface-500 mt-1">Source: {tool.source}</p>}
            {isMcpTool && <p className="text-xs text-surface-500 mt-1">Managed on the <Link to="/mcp" className="text-primary-400">MCP page</Link></p>}
          </div>
        </div>
        <FunctionDesignPanel design={tool.design} />
        {tool.config && (
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-2">Configuration</h3>
            <pre className="text-xs text-surface-400 font-mono bg-surface-800/50 p-3 rounded-lg overflow-auto max-h-60">{JSON.stringify(tool.config, null, 2)}</pre>
          </div>
        )}
        {tab === 'workspace' && canWrite && (
          <div className="glass-panel p-5">
            <h3 className="font-medium mb-1">Test run</h3>
            <p className="text-xs text-surface-500 mb-3">Runs the tool right here, through the same retry and circuit breaker the agent run uses. No need to wire it into an agent first.</p>
            {(() => {
              const fields = testFieldsFromSchema(tool.schema_definition)
              if (fields.length === 0) {
                // No declared schema is not "takes no arguments"
                // (#552): a Python tool can read params in code
                // without declaring them. Only an explicit empty
                // properties schema means truly no arguments.
                const schema = tool.schema_definition as { properties?: unknown; parameters?: { properties?: unknown } } | null
                const props = schema?.parameters?.properties ?? schema?.properties
                const declaredNone = props != null && typeof props === 'object' && Object.keys(props).length === 0
                return (
                  <p className="text-sm text-surface-400 mb-3">
                    {declaredNone
                      ? 'This tool takes no arguments. Run it as-is.'
                      : 'No argument schema declared for this tool, so there are no fields to fill. It may still read arguments in code; add a schema to test with inputs.'}
                  </p>
                )
              }
              return (
                <div className="space-y-3 mb-3">
                  {fields.map((f) => (
                    <div key={f.name}>
                      <label htmlFor={`test-arg-${f.name}`} className="block text-sm font-medium text-surface-300 mb-1.5">
                        {f.name}{f.required ? ' *' : ''}{f.description ? ` — ${f.description}` : ''}
                      </label>
                      {f.type === 'boolean' ? (
                        <select
                          id={`test-arg-${f.name}`}
                          value={testValues[f.name] ?? ''}
                          onChange={(e) => setTestValues({ ...testValues, [f.name]: e.target.value })}
                          className="input-field"
                        >
                          <option value="">—</option>
                          <option value="true">true</option>
                          <option value="false">false</option>
                        </select>
                      ) : f.type === 'object' || f.type === 'array' ? (
                        <textarea
                          id={`test-arg-${f.name}`}
                          value={testValues[f.name] ?? ''}
                          onChange={(e) => setTestValues({ ...testValues, [f.name]: e.target.value })}
                          rows={2}
                          className="input-field font-mono text-sm min-h-[60px] resize-none"
                          placeholder={f.type === 'array' ? '["a", "b"]' : '{"key": "value"}'}
                        />
                      ) : (
                        <input
                          id={`test-arg-${f.name}`}
                          type={f.type === 'integer' || f.type === 'number' ? 'number' : 'text'}
                          value={testValues[f.name] ?? ''}
                          onChange={(e) => setTestValues({ ...testValues, [f.name]: e.target.value })}
                          className="input-field"
                          placeholder={f.type === 'integer' || f.type === 'number' ? '0' : `Enter ${f.name}`}
                        />
                      )}
                    </div>
                  ))}
                </div>
              )
            })()}
            <div className="flex items-center gap-2 mt-3">
              <button onClick={() => runTestClick(testFieldsFromSchema(tool.schema_definition))} disabled={testing} className="btn-primary">Run test</button>
              {testing && <span className="text-xs text-surface-500">Running…</span>}
            </div>
            {testResult && (testResult.ok ? (
              <div className="mt-3">
                <p role="status" className="text-sm bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 p-3 rounded-lg break-words">{summarizeTestResult(testResult.data)}</p>
                <details className="mt-2">
                  <summary className="text-xs text-surface-400 cursor-pointer">Raw result JSON</summary>
                  <pre className="text-xs font-mono bg-surface-800/50 p-3 rounded-lg overflow-auto max-h-60 mt-2">{JSON.stringify(testResult.data, null, 2)}</pre>
                </details>
              </div>
            ) : (
              <div role="alert" className="text-sm bg-red-500/10 border border-red-500/30 text-red-300 p-3 rounded-lg mt-3 break-words">
                {testResult.error}
              </div>
            ))}
          </div>
        )}
        {editing && canAdmin && (
          <ToolForm wsId={wsId} initial={editing} submitting={updating} onSubmit={(d) => update({ id: editing.id, d })} onClose={() => setEditing(null)} />
        )}
      </div>
    )
  }

  // ── List View ──
  return (
    <div className="space-y-6">
      <PageHeader
        title="Tools"
        subtitle={isError ? undefined : isLoading ? 'Loading tools…' : `${shownCount} tool${shownCount !== 1 ? 's' : ''}`}
        workspacePicker
        actions={isGuest ? (<Link to="/login?next=/tools&reason=Creating+tools+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating tools needs an account"><PlusIcon size={16} />Sign in to create</Link>) : canAdmin ? (<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Tool</button>) : undefined}
      />

      {/* Tabs + Search */}
      <div className="flex flex-wrap items-center gap-3">
        <TabBar
          tabs={TOOL_TABS}
          active={tab}
          onChange={setTab}
        />
        <div className="relative flex-1 max-w-xs">
          <SearchIcon size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-surface-500" />
          <input
            type="text"
            placeholder="Search tools..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="input-field pl-9 py-2 text-sm"
          />
        </div>
        <select
          aria-label="Filter by type"
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="input-field py-2 text-sm w-auto"
        >
          <option value="all">All types</option>
          {toolTypes.map((t) => <option key={t} value={t}>{t}</option>)}
        </select>
        {(
          <label className="flex items-center gap-1.5 text-xs text-surface-400 cursor-pointer">
            <input type="checkbox" checked={showDisabled} onChange={(e) => setShowDisabled(e.target.checked)} />
            Show disabled
          </label>
        )}
      </div>

      {isError && shownCount > 0 && <StaleBadge onRetry={refetchList} />}
      {tab === 'workspace' && wsFetching && !wsLoading && <UpdatingBadge />}
      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : isError && shownCount === 0 ? (
        <ListErrorCard title="Could not load tools" error={listError} onRetry={refetchList} />
      ) : shownCount === 0 ? (
        <EmptyState
          icon={<WrenchIcon size={24} />}
          title={search || typeFilter !== 'all' ? 'No matching tools' : 'No tools found'}
          description={search ? `No tools match "${search}". Try a different search.` : typeFilter !== 'all' ? `No ${typeFilter} tools in this workspace yet.` : 'Create your first tool to extend agent capabilities.'}
          action={!search && typeFilter === 'all' && canAdmin ? <button onClick={() => setShowCreate(true)} className="btn-primary">Create Tool</button> : undefined}
        />
      ) : (
        <div className="grid gap-3">
          {filtered.map((tool) => (
            <div key={tool.id} className={`card flex items-center justify-between group cursor-pointer hover:border-surface-600/50 transition-all ${tool.is_active === false ? 'opacity-60' : ''}`} onClick={() => setDetailId(tool.id)}>
              <div className="flex items-center gap-4 min-w-0">
                <div className="w-10 h-10 rounded-xl bg-surface-800 border border-surface-700/50 flex items-center justify-center flex-shrink-0">
                  {toolTypeIcon(tool)}
                </div>
                <div className="min-w-0">
                  <p className="font-medium truncate group-hover:text-primary-400 transition-colors">{tool.name}{tool.is_active === false && <span className="text-xs text-amber-400 ml-2">disabled</span>}</p>
                  <p className="text-xs text-surface-500 truncate" title={tool.description}>{tool.slug} · {tool.tool_type}{tool.description ? ` · ${truncateAtWord(tool.description, 60)}` : ''}</p>
                  <span className="mt-1 flex gap-1.5">{tool.config_status === 'not_configured' && <span className="chip text-[10px] text-amber-400" title={tool.config_hint ?? undefined}>Not configured</span>}<DesignBadge design={tool.design} />{tool.design && <span className="chip text-[10px]">{tool.design.metadata.access} · {tool.design.metadata.approval === 'required' ? 'approval' : 'no approval'} · retries {tool.design.metadata.retry.max_retries}</span>}</span>
                </div>
              </div>
              <div className="flex items-center gap-1 flex-shrink-0">
                {canAdmin && tab === 'workspace' && (
                <>
                <button
                  onClick={(e) => { e.stopPropagation(); setEditing(tool) }}
                  className="p-1.5 rounded-lg text-surface-500 hover:text-surface-200 hover:bg-surface-700/50 transition-all"
                  title="Edit tool"
                >
                  Edit
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); toggleActive({ id: tool.id, active: tool.is_active === false }) }}
                  className="p-1.5 rounded-lg text-surface-500 hover:text-surface-200 hover:bg-surface-700/50 transition-all"
                  title={tool.is_active === false ? 'Enable tool' : 'Disable tool'}
                >
                  {tool.is_active === false ? 'Enable' : 'Disable'}
                </button>
                </>
                )}
                {canAdmin && !isGuest && tool.tool_type !== 'connector' && (
                <button
                  onClick={(e) => { e.stopPropagation(); duplicateTool(tool.id) }}
                  disabled={duplicating}
                  className="p-1.5 rounded-lg text-surface-500 hover:text-surface-200 hover:bg-surface-700/50 transition-all"
                  title="Duplicate tool into this workspace"
                >
                  Duplicate
                </button>
                )}
                {canAdmin && (
                <button
                  onClick={(e) => { e.stopPropagation(); confirm.danger('Delete Tool?', `Delete "${tool.name}"? Workspace tools move to Trash and can be restored there. Agent bindings are removed either way.`, async () => removeTool(tool.id)) }}
                  className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all"
                  title="Delete tool"
                >
                  <Trash2Icon size={14} />
                </button>
                )}
                <ChevronRightIcon size={16} className="text-surface-500" />
              </div>
            </div>
          ))}
        </div>
      )}
      {tab === 'workspace' && filteredMcp.length > 0 && (
        <div className="space-y-3">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="font-medium flex items-center gap-2">
              <CpuIcon size={16} className="text-primary-400" />
              MCP tools ({filteredMcp.length})
            </h2>
            <Link to="/mcp" className="text-xs text-primary-400 shrink-0">Manage servers on the MCP page</Link>
          </div>
          <p className="text-xs text-surface-500">Tools from the workspace's enabled MCP servers. Click one to test it, then bind it to an agent from the agent's Tools tab.</p>
          <div className="grid gap-3">
            {filteredMcp.map((tool) => (
              <div key={tool.id} className="card flex items-center justify-between group cursor-pointer hover:border-surface-600/50 transition-all" onClick={() => setDetailId(tool.id)}>
                <div className="flex items-center gap-4 min-w-0">
                  <div className="w-10 h-10 rounded-xl bg-surface-800 border border-surface-700/50 flex items-center justify-center flex-shrink-0">
                    <CpuIcon size={18} className="text-primary-400" />
                  </div>
                  <div className="min-w-0">
                    <p className="font-medium truncate group-hover:text-primary-400 transition-colors">{tool.name}</p>
                    <p className="text-xs text-surface-500 truncate" title={tool.description}>{tool.slug} · mcp · {tool.server_name}{tool.description ? ` · ${truncateAtWord(tool.description, 60)}` : ''}</p>
                  </div>
                </div>
                <ChevronRightIcon size={16} className="text-surface-500 flex-shrink-0" />
              </div>
            ))}
          </div>
        </div>
      )}
      {showCreate && !isGuest && canAdmin && (
        <ToolForm wsId={wsId} submitting={creating} onSubmit={(d) => create(d)} onClose={() => setShowCreate(false)} />
      )}
      {editing && canAdmin && (
        <ToolForm wsId={wsId} initial={editing} submitting={updating} onSubmit={(d) => update({ id: editing.id, d })} onClose={() => setEditing(null)} />
      )}
    </div>
  )
}
