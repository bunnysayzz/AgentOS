import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { truncateAtWord } from '@/utils/truncate'
import CreateModal from '@/components/CreateModal'
import { keys } from '@/api/keys'
import { runBrowserPyodide } from '@/utils/browserPyodide'
import FunctionDesignPanel, { type FunctionDesignReport } from '@/components/FunctionDesign'

export type ToolKind = 'http' | 'mcp' | 'python'

export interface ToolFormPayload {
  name: string
  slug: string
  description: string
  tool_type: string
  source: string | null
  schema_definition: Record<string, unknown>
  parameters: Record<string, unknown>
  auth_type: string
  auth_config: Record<string, unknown> | null
  retry_config: Record<string, unknown>
}

/** A stored tool row, as the API returns it, for edit prefill. */
export interface ToolRow {
  id: string
  name: string
  slug: string
  description?: string
  tool_type: string
  source?: string | null
  schema_definition?: Record<string, unknown> | null
  parameters?: Record<string, unknown> | null
  auth_type?: string
  has_auth_config?: boolean
  is_active?: boolean
  retry_config?: Record<string, unknown> | null
}

interface SchemaField {
  name: string
  type: string
  required: boolean
  description: string
}

interface McpServer {
  id: string
  name: string
  tools: { name: string; description?: string; inputSchema?: Record<string, unknown> }[] | null
}

const FIELD_TYPES = ['string', 'integer', 'number', 'boolean', 'object', 'array']
const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']

/**
 * One-click Python examples. Writing code plus matching the network
 * allowlist host plus building the schema plus typing test JSON is
 * four chances to mistype; an example fills all four at once, then
 * Test run proves it. The two API examples call real no-key APIs
 * through the host http_request allowlist.
 */
interface PythonExample {
  label: string
  name: string
  description: string
  code: string
  network: string
  allowlist: string
  fields: SchemaField[]
  testArgs: string
}

const PYTHON_EXAMPLES: PythonExample[] = [
  {
    label: 'Currency rate (real API)',
    name: 'Currency Rate (Python)',
    description: 'Live currency rate from Frankfurter through http_request. No API key. Use when the user asks what one currency is worth in another.',
    code: [
      'import json',
      '',
      'async def run(params):',
      "    base = params.get('base') or 'USD'",
      "    symbols = params.get('symbols') or 'INR'",
      '    resp = await http_request(',
      "        f'https://api.frankfurter.dev/v1/latest?base={base}&symbols={symbols}')",
      "    if resp['status'] != 200:",
      '        return resp',
      "    return {'status': 200, 'data': json.loads(resp['text'])}",
      '',
    ].join('\n'),
    network: 'allowlist',
    allowlist: 'api.frankfurter.dev',
    fields: [
      { name: 'base', type: 'string', required: false, description: 'Base currency code, e.g. USD' },
      { name: 'symbols', type: 'string', required: false, description: 'Currency code to convert to, e.g. INR' },
    ],
    testArgs: '{"base": "USD", "symbols": "INR"}',
  },
  {
    label: 'Weather (real API)',
    name: 'Weather (Python)',
    description: 'Current weather from Open-Meteo through http_request. No API key. Use when the user asks about weather at a latitude and longitude.',
    code: [
      'import json',
      '',
      'async def run(params):',
      "    lat = params.get('latitude') or 12.97",
      "    lon = params.get('longitude') or 77.59",
      '    resp = await http_request(',
      "        f'https://api.open-meteo.com/v1/forecast?latitude={lat}'",
      "        f'&longitude={lon}&current=temperature_2m,wind_speed_10m')",
      "    if resp['status'] != 200:",
      '        return resp',
      "    return {'status': 200, 'data': json.loads(resp['text'])}",
      '',
    ].join('\n'),
    network: 'allowlist',
    allowlist: 'api.open-meteo.com',
    fields: [
      { name: 'latitude', type: 'number', required: false, description: 'Latitude, e.g. 12.97 for Bangalore' },
      { name: 'longitude', type: 'number', required: false, description: 'Longitude, e.g. 77.59 for Bangalore' },
    ],
    testArgs: '{"latitude": 12.97, "longitude": 77.59}',
  },
  {
    label: 'Orders summary (no network)',
    name: 'Orders Summary (Python)',
    description: 'Summarize orders by city in the Monty sandbox. No API key, no network. Use when the user gives orders and wants per-city totals.',
    code: [
      'def run(params):',
      '    totals = {}',
      "    for order in params.get('orders') or []:",
      "        city = order['city']",
      "        totals[city] = totals.get(city, 0) + order['amount']",
      '    top = max(totals, key=lambda c: totals[c]) if totals else None',
      "    return {'totals': totals, 'top_city': top,",
      "            'grand_total': sum(totals.values()),",
      "            'order_count': len(params.get('orders') or [])}",
      '',
    ].join('\n'),
    network: 'off',
    allowlist: '',
    fields: [
      { name: 'orders', type: 'array', required: true, description: 'Orders to summarize, each {city, amount}' },
    ],
    testArgs: '{"orders": [{"city": "Bangalore", "amount": 1200}, {"city": "Delhi", "amount": 800}, {"city": "Bangalore", "amount": 600}]}',
  },
]

function slugify(name: string): string {
  return name
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 128)
}

function schemaToFields(schema: Record<string, unknown> | null | undefined): SchemaField[] {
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

function fieldsToSchema(fields: SchemaField[]): Record<string, unknown> {
  const properties: Record<string, unknown> = {}
  const required: string[] = []
  for (const f of fields) {
    if (!f.name.trim()) continue
    properties[f.name.trim()] = {
      type: f.type,
      ...(f.description.trim() ? { description: f.description.trim() } : {}),
    }
    if (f.required) required.push(f.name.trim())
  }
  return { type: 'object', properties, required }
}

interface ToolFormProps {
  wsId: string
  /** When set, the form edits this tool instead of creating one. */
  initial?: ToolRow | null
  submitting: boolean
  onSubmit: (payload: ToolFormPayload) => void
  onClose: () => void
}

/**
 * Create / edit a tool that can actually run.
 *
 * Two kinds only, both with a real executor behind them:
 * - HTTP: wraps any API (base URL + path template with {param} fills,
 *   method, headers, body template, auth via Secrets refs).
 * - MCP server tool: picks one tool from a connected MCP server and
 *   stores it as a first-class workspace tool row, so an agent can
 *   bind that one tool without enabling the whole server for everyone.
 *
 * The input schema is built with a field builder; raw JSON lives under
 * Advanced, never as the only path. Nothing here stores a secret: auth
 * values are {{secrets.NAME}} refs, picked from the workspace Secrets
 * list and resolved server-side at call time.
 */
export default function ToolForm({ wsId, initial, submitting, onSubmit, onClose }: ToolFormProps) {
  const isEdit = !!initial
  const [kind, setKind] = useState<ToolKind>(initial?.tool_type === 'mcp' ? 'mcp' : initial?.tool_type === 'python' ? 'python' : 'http')
  const [name, setName] = useState(initial?.name || '')
  // The slug is always derived from the name, never typed: on create it
  // follows the name as typed; on edit the stored slug stays until the
  // name changes, so renaming is the only thing that re-slugs a tool.
  const [slug, setSlug] = useState(initial?.slug || '')
  const [description, setDescription] = useState(initial?.description || '')
  // Advanced holds the fields most tools never need: timeout, headers,
  // body template, and the raw-JSON schema editor.
  const [showAdvanced, setShowAdvanced] = useState(false)

  // ── HTTP fields ──
  const [baseUrl, setBaseUrl] = useState(initial?.source || '')
  const [method, setMethod] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.method || 'GET'),
  )
  const [urlTemplate, setUrlTemplate] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.url_template || ''),
  )
  const [headers, setHeaders] = useState<{ key: string; value: string }[]>(() => {
    const stored = (initial?.parameters as Record<string, unknown> | undefined)?.headers as
      | Record<string, string>
      | undefined
    if (!stored) return []
    return Object.entries(stored).map(([key, value]) => ({ key, value: String(value) }))
  })
  const [bodyTemplate, setBodyTemplate] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.body_template || ''),
  )
  const [authType, setAuthType] = useState(initial?.auth_type || 'none')
  // Saved auth is never sent back to the browser: blank means keep
  // the stored config on edit, type a new ref to replace it.
  const [authValue, setAuthValue] = useState('')
  const [authHeader, setAuthHeader] = useState('X-Api-Key')
  const [timeout, setTimeout] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.timeout_seconds || '30'),
  )

  // ── MCP fields ──
  const [serverId, setServerId] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.mcp_server_id || ''),
  )
  const [mcpToolName, setMcpToolName] = useState(
    String((initial?.parameters as Record<string, unknown> | undefined)?.mcp_tool_name || ''),
  )

  // ── Python fields ──
  const initialParams = (initial?.parameters as Record<string, unknown> | undefined) || {}
  const [code, setCode] = useState(
    String(initialParams.code || 'def run(params):\n    return {"echo": params}\n'),
  )
  const [sandboxProvider, setSandboxProvider] = useState(String(initialParams.sandbox_provider || 'auto'))
  const [network, setNetwork] = useState(String(initialParams.network || 'off'))
  const [allowlist, setAllowlist] = useState(
    Array.isArray(initialParams.allowlist) ? (initialParams.allowlist as string[]).join(', ') : '',
  )
  const [testArgs, setTestArgs] = useState('{}')
  const [testResult, setTestResult] = useState<string>('')
  const [testing, setTesting] = useState(false)
  const { data: sandboxStatus } = useQuery({
    queryKey: keys.sandboxStatus(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/tools/sandbox-status`).then((r) => r.data),
    enabled: kind === 'python',
  })

  const runPythonTest = async () => {
    setTesting(true)
    setTestResult('')
    try {
      const args = JSON.parse(testArgs || '{}')
      if (sandboxProvider === 'browser_pyodide') {
        const result = await runBrowserPyodide(code, args)
        setTestResult(JSON.stringify(result, null, 2))
        return
      }
      const r = await api.post(`/workspaces/${wsId}/tools/python-test`, {
        code,
        args,
        sandbox_provider: sandboxProvider,
        network,
        allowlist: allowlist.split(',').map((h) => h.trim()).filter(Boolean),
      })
      setTestResult(JSON.stringify(r.data, null, 2))
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setTestResult(detail || 'Test failed. Check the code and sandbox setup.')
    } finally {
      setTesting(false)
    }
  }

  // ── Schema builder ──
  const [fields, setFields] = useState<SchemaField[]>(() => schemaToFields(initial?.schema_definition))
  const applyPythonExample = (example: PythonExample) => {
    setCode(example.code)
    setNetwork(example.network)
    setAllowlist(example.allowlist)
    setFields(example.fields)
    setTestArgs(example.testArgs)
    setTestResult('')
    if (!name.trim()) setName(example.name)
    if (!description.trim()) setDescription(example.description)
  }

  // The allowlist host must match the host in the code exactly, and
  // typing it twice is where it goes wrong. Pull the https hosts out
  // of the code instead.
  const fillAllowlistFromCode = () => {
    const hosts = [...code.matchAll(/https:\/\/([a-z0-9.-]+)/gi)]
      .map((m) => m[1].toLowerCase())
    const unique = [...new Set(hosts)]
    if (unique.length > 0) {
      setNetwork('allowlist')
      setAllowlist(unique.join(', '))
    }
  }

  const [rawJson, setRawJson] = useState(false)
  const [rawSchema, setRawSchema] = useState('')
  const [error, setError] = useState('')
  const [maxRetries, setMaxRetries] = useState(
    String((initial?.retry_config as Record<string, unknown> | undefined)?.max_retries ?? 1),
  )
  const [backoffSeconds, setBackoffSeconds] = useState(
    String((initial?.retry_config as Record<string, unknown> | undefined)?.backoff_seconds ?? 1),
  )
  const [design, setDesign] = useState<FunctionDesignReport | null>(null)

  const { data: servers } = useQuery({
    queryKey: keys.customMcpServers(wsId),
    queryFn: () => api.get<McpServer[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: kind === 'mcp',
  })

  // Secrets for the auth picker: a dropdown of {{secrets.NAME}} refs,
  // so nobody has to type a ref (or a raw key) by hand.
  const { data: workspaceSecrets } = useQuery({
    queryKey: keys.secrets(wsId),
    queryFn: () =>
      api
        .get<{ id: string; name: string; slug: string }[]>(`/workspaces/${wsId}/secrets/`)
        .then((r) => r.data),
    enabled: kind === 'http',
  })
  const secretOptions = Array.isArray(workspaceSecrets) ? workspaceSecrets : []

  // Live function-design check against the server lint, debounced.
  // The draft never carries auth values; the endpoint ignores them.
  useEffect(() => {
    if (!name.trim()) { setDesign(null); return }
    const timer = window.setTimeout(() => {
      Promise.resolve(api.post(`/workspaces/${wsId}/tools/design-check`, {
        id: initial?.id,
        name: name.trim(),
        slug: slugify(name),
        description: description.trim(),
        tool_type: kind,
        schema_definition: kind === 'mcp' && selectedMcpTool?.inputSchema
          ? { parameters: selectedMcpTool.inputSchema }
          : fieldsToSchema(fields),
        parameters: kind === 'http' ? { method } : kind === 'python' ? { code, network } : { mcp_server_id: serverId },
        retry_config: {
          max_retries: Number(maxRetries) || 0,
          backoff_seconds: Number(backoffSeconds) || 0,
        },
      })).then((r) => setDesign(r.data as FunctionDesignReport)).catch(() => setDesign(null))
    }, 500)
    return () => window.clearTimeout(timer)
    // selectedMcpTool is derived from serverId + mcpToolName below.
  }, [wsId, name, description, kind, method, fields, maxRetries, backoffSeconds, serverId, mcpToolName])

  const selectedServer = useMemo(
    () => (servers || []).find((s) => s.id === serverId),
    [servers, serverId],
  )
  const selectedMcpTool = useMemo(
    () => (selectedServer?.tools || []).find((t) => t.name === mcpToolName),
    [selectedServer, mcpToolName],
  )

  // Picking an MCP tool fills name/description/schema from the server.
  // Done in the select handler, not an effect, so there is no stale
  // closure to lint around.
  const pickMcpTool = (toolName: string) => {
    setMcpToolName(toolName)
    if (isEdit) return
    const picked = (selectedServer?.tools || []).find((t) => t.name === toolName)
    if (!picked) return
    setName((current) => (current.trim() ? current : picked.name))
    if (picked.description) setDescription(picked.description)
  }

  useEffect(() => {
    if (!isEdit) setSlug(slugify(name))
  }, [name, isEdit])

  const submit = () => {
    setError('')
    if (!name.trim()) return setError('Name is required.')
    const finalSlug = (slug.trim() || slugify(name)) as string
    if (!/^[a-z0-9-]+$/.test(finalSlug)) {
      return setError('Slug must be lowercase letters, numbers and dashes only.')
    }

    let schema: Record<string, unknown>
    if (kind === 'mcp' && selectedMcpTool?.inputSchema) {
      schema = { parameters: selectedMcpTool.inputSchema }
    } else if (rawJson) {
      try {
        const parsed: unknown = JSON.parse(rawSchema || '{}')
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not an object')
        schema = parsed as Record<string, unknown>
      } catch {
        return setError('Input schema must be a valid JSON object.')
      }
    } else {
      schema = fieldsToSchema(fields)
    }

    if (kind === 'http') {
      if (!baseUrl.trim()) return setError('Base URL is required for an HTTP tool.')
      try {
        new URL(baseUrl.trim())
      } catch {
        return setError('Base URL must be a valid URL, e.g. https://api.example.com.')
      }
      let body: unknown = undefined
      if (bodyTemplate.trim()) {
        try {
          body = JSON.parse(bodyTemplate)
        } catch {
          return setError('Body template must be valid JSON, or leave it empty.')
        }
      }
      const headerMap: Record<string, string> = {}
      for (const h of headers) {
        if (h.key.trim()) headerMap[h.key.trim()] = h.value
      }
      const timeoutNum = parseInt(timeout, 10)
      const authConfig: Record<string, unknown> | null =
        authType === 'none'
          ? null
          : authType === 'bearer'
            ? { token: authValue.trim() }
            : { header: authHeader.trim() || 'X-Api-Key', api_key: authValue.trim() }
      if (authType !== 'none' && !authValue.trim() && !(isEdit && initial?.has_auth_config)) {
        return setError('Auth is on: paste a {{secrets.NAME}} ref as the token, or switch auth off.')
      }
      onSubmit({
        name: name.trim(),
        slug: finalSlug,
        description: description.trim(),
        tool_type: 'http',
        source: baseUrl.trim(),
        schema_definition: schema,
        parameters: {
          url_template: urlTemplate.trim(),
          method,
          headers: headerMap,
          ...(body !== undefined ? { body_template: body } : {}),
          timeout_seconds: Number.isNaN(timeoutNum) ? 30 : Math.max(1, Math.min(timeoutNum, 60)),
        },
        auth_type: authType,
        auth_config: authConfig,
        retry_config: {
          max_retries: Math.max(0, Math.min(5, Number(maxRetries) || 0)),
          backoff_seconds: Math.max(0, Number(backoffSeconds) || 0),
          max_backoff_seconds: 30,
        },
      })
      return
    }

    if (kind === 'python') {
      if (!code.trim()) return setError('Write the Python code first.')
      onSubmit({
        name: name.trim(),
        slug: finalSlug,
        description: description.trim(),
        tool_type: 'python',
        source: 'python',
        schema_definition: schema,
        parameters: {
          code,
          // Browser Pyodide is test-only; saved tools run server-side.
          sandbox_provider: sandboxProvider === 'browser_pyodide' ? 'auto' : sandboxProvider,
          network,
          allowlist: allowlist.split(',').map((h) => h.trim()).filter(Boolean),
          timeout_seconds: 30,
        },
        auth_type: 'none',
        auth_config: null,
        retry_config: { max_retries: 0, backoff_seconds: 0, max_backoff_seconds: 30 },
      })
      return
    }

    // MCP server tool
    if (!serverId) return setError('Pick an MCP server.')
    if (!mcpToolName) return setError('Pick a tool on that server.')
    onSubmit({
      name: name.trim(),
      slug: finalSlug,
      description: description.trim(),
      tool_type: 'mcp',
      source: selectedServer?.name ? `mcp:${selectedServer.name}` : 'mcp',
      schema_definition: schema,
      parameters: {
        mcp_server_id: serverId,
        mcp_tool_name: mcpToolName,
        mcp_server_name: selectedServer?.name || '',
      },
      auth_type: 'none',
      auth_config: null,
      retry_config: {
        max_retries: Math.max(0, Math.min(5, Number(maxRetries) || 0)),
        backoff_seconds: Math.max(0, Number(backoffSeconds) || 0),
        max_backoff_seconds: 30,
      },
    })
  }

  const addField = () => setFields([...fields, { name: '', type: 'string', required: false, description: '' }])

  return (
    <CreateModal
      title={isEdit ? 'Edit Tool' : 'Create Tool'}
      subtitle={
        isEdit
          ? 'Change how this tool runs. Agents bound to it pick up the new version on their next run.'
          : 'A tool that can actually run: wrap an API, or bind one tool from a connected MCP server.'
      }
      onClose={onClose}
      wide
      footer={
        <>
          <button onClick={onClose} className="btn-secondary">Cancel</button>
          <button onClick={submit} disabled={submitting || !name.trim()} className="btn-primary">
            {submitting ? 'Saving…' : isEdit ? 'Save changes' : 'Create tool'}
          </button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <p className="text-sm text-red-400" role="alert">{error}</p>}

        {/* Kind picker */}
        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Kind</label>
          <div className="flex gap-2" role="tablist" aria-label="Tool kind">
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'http'}
              onClick={() => setKind('http')}
              className={kind === 'http' ? 'btn-primary flex-1' : 'btn-secondary flex-1'}
            >
              HTTP API
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'mcp'}
              onClick={() => setKind('mcp')}
              className={kind === 'mcp' ? 'btn-primary flex-1' : 'btn-secondary flex-1'}
            >
              MCP server tool
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={kind === 'python'}
              onClick={() => setKind('python')}
              className={kind === 'python' ? 'btn-primary flex-1' : 'btn-secondary flex-1'}
            >
              Python code
            </button>
          </div>
          <p className="text-xs text-surface-500 mt-1.5">
            {kind === 'http'
              ? 'Wraps any HTTP API: the model fills the path and body from the schema below.'
              : kind === 'python'
                ? 'Your Python runs in a sandbox on this server (Monty by default, no external key), never unsandboxed on the host. Monty is a Python subset: no numpy, pandas or requests. Approval is required in agent runs.'
                : 'Binds one tool from a connected MCP server as a first-class workspace tool. The rest of that server stays out of your agents.'}
          </p>
        </div>

        <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="My Tool" value={name} onChange={(e) => setName(e.target.value)} className="input-field" />{name.trim() && <p className="text-xs text-surface-500 mt-1">Saved as /{slugify(name)}. The slug is made from the name, there is nothing to type.</p>}</div>
        <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Description</label><textarea placeholder="What does this tool do?" value={description} onChange={(e) => setDescription(e.target.value)} className="input-field min-h-[60px] resize-none" rows={2} /></div>

        {kind === 'http' && (
          <>
            <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Base URL</label><input type="text" placeholder="https://api.example.com" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} className="input-field" /></div>
            <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Method</label><select value={method} onChange={(e) => setMethod(e.target.value)} className="input-field">{METHODS.map((m) => <option key={m} value={m}>{m}</option>)}</select></div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5">URL path template</label>
              <input type="text" placeholder="/users/{user_id}" value={urlTemplate} onChange={(e) => setUrlTemplate(e.target.value)} className="input-field font-mono text-sm" />
              <p className="text-xs text-surface-500 mt-1">Appended to the base URL. {'{name}'} placeholders are filled from the tool arguments; leave empty to call the base URL itself.</p>
            </div>
            <div>
              <button
                type="button"
                onClick={() => {
                  if (showAdvanced && rawJson) {
                    // Closing Advanced parses any raw JSON back into the
                    // builder, so edits made there are not lost.
                    try {
                      const parsed: unknown = JSON.parse(rawSchema || '{}')
                      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                        setFields(schemaToFields(parsed as Record<string, unknown>))
                      }
                    } catch {
                      // Invalid JSON stays in the textarea; submit reports it.
                    }
                    setRawJson(false)
                  }
                  setShowAdvanced(!showAdvanced)
                }}
                className="text-sm text-primary-400 hover:underline"
                aria-expanded={showAdvanced}
              >
                {showAdvanced ? 'Hide advanced options' : 'Advanced: timeout, headers, body template'}
              </button>
            </div>
            {showAdvanced && (
              <>
                <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Timeout (seconds)</label><input type="number" min={1} max={60} value={timeout} onChange={(e) => setTimeout(e.target.value)} className="input-field" /></div>
                <div>
                  <label className="block text-sm font-medium text-surface-300 mb-1.5">Headers</label>
                  {headers.map((h, i) => (
                    <div key={i} className="flex gap-2 mb-2">
                      <input type="text" placeholder="X-Tenant" aria-label="Header name" value={h.key} onChange={(e) => setHeaders(headers.map((x, j) => (j === i ? { ...x, key: e.target.value } : x)))} className="input-field flex-1" />
                      <input type="text" placeholder="value or {{secrets.NAME}}" aria-label="Header value" value={h.value} onChange={(e) => setHeaders(headers.map((x, j) => (j === i ? { ...x, value: e.target.value } : x)))} className="input-field flex-1 font-mono text-sm" />
                      <button type="button" onClick={() => setHeaders(headers.filter((_, j) => j !== i))} className="btn-secondary px-3" aria-label="Remove header">×</button>
                    </div>
                  ))}
                  <button type="button" onClick={() => setHeaders([...headers, { key: '', value: '' }])} className="btn-secondary text-sm">+ Add header</button>
                </div>
                <div>
                  <label className="block text-sm font-medium text-surface-300 mb-1.5">Body template (JSON, optional)</label>
                  <textarea placeholder='{"key": "{value}"}' value={bodyTemplate} onChange={(e) => setBodyTemplate(e.target.value)} className="input-field font-mono text-sm min-h-[60px] resize-none" rows={2} />
                  <p className="text-xs text-surface-500 mt-1">Sent as the JSON body on POST, PUT and PATCH. Leave empty to send the tool arguments as the body.</p>
                </div>
              </>
            )}
            <div>
              <label htmlFor="tool-auth-type" className="block text-sm font-medium text-surface-300 mb-1.5">Auth</label>
              <select id="tool-auth-type" value={authType} onChange={(e) => setAuthType(e.target.value)} className="input-field">
                <option value="none">None</option>
                <option value="bearer">Bearer token</option>
                <option value="api_key">API key header</option>
              </select>
              {authType !== 'none' && (
                <div className="mt-2 space-y-2">
                  {authType === 'api_key' && (
                    <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Header name</label><input type="text" value={authHeader} onChange={(e) => setAuthHeader(e.target.value)} className="input-field" placeholder="X-Api-Key" /></div>
                  )}
                  <div>
                    <label className="block text-sm font-medium text-surface-300 mb-1.5">Token</label>
                    <input type="text" value={authValue} onChange={(e) => setAuthValue(e.target.value)} className="input-field font-mono text-sm" placeholder="{{secrets.MY_API_KEY}}" />
                    <p className="text-xs text-surface-500 mt-1">Use a {'{{secrets.NAME}}'} ref to a workspace Secret. The value is resolved server-side at call time and never stored in the tool.</p>
                  </div>
                  <div>
                    <label htmlFor="tool-auth-secret" className="block text-sm font-medium text-surface-300 mb-1.5">Or pick a saved secret</label>
                    <select
                      id="tool-auth-secret"
                      value=""
                      onChange={(e) => { if (e.target.value) setAuthValue(`{{secrets.${e.target.value}}}`) }}
                      className="input-field"
                    >
                      <option value="">Pick a secret…</option>
                      {secretOptions.map((s) => (
                        <option key={s.id} value={s.slug}>{s.name} ({`{{secrets.${s.slug}}}`})</option>
                      ))}
                    </select>
                    {secretOptions.length === 0 && (
                      <p className="text-xs text-surface-500 mt-1">No secrets saved yet. <Link to="/secrets" className="text-primary-400 hover:underline">Add one on the Secrets page</Link>.</p>
                    )}
                  </div>
                </div>
              )}
            </div>
          </>
        )}

        {kind === 'mcp' && (
          <>
            <div>
              <label htmlFor="mcp-server-select" className="block text-sm font-medium text-surface-300 mb-1.5">MCP server</label>
              <select
                id="mcp-server-select"
                value={serverId}
                onChange={(e) => { setServerId(e.target.value); setMcpToolName('') }}
                className="input-field"
              >
                <option value="">Select a server…</option>
                {(servers || []).map((s) => (
                  <option key={s.id} value={s.id}>{s.name}{s.tools ? ` (${s.tools.length} tools)` : ''}</option>
                ))}
              </select>
              {servers && servers.length === 0 && (
                <div className="mt-2 space-y-2">
                  <p className="text-xs text-surface-500">No MCP servers connected yet.</p>
                  <Link to="/mcp" className="btn-secondary text-sm inline-flex items-center gap-2">Add a server on the MCP page</Link>
                </div>
              )}
            </div>
            {selectedServer && (
              <div>
                <label htmlFor="mcp-tool-select" className="block text-sm font-medium text-surface-300 mb-1.5">Tool on this server</label>
                <select id="mcp-tool-select" value={mcpToolName} onChange={(e) => pickMcpTool(e.target.value)} className="input-field">
                  <option value="">Select a tool…</option>
                  {(selectedServer.tools || []).map((t) => (
                    <option key={t.name} value={t.name}>{t.name}{t.description ? ` — ${truncateAtWord(t.description, 60)}` : ''}</option>
                  ))}
                </select>
                {selectedMcpTool?.inputSchema && (
                  <p className="text-xs text-surface-500 mt-1">Arguments come from the server tool schema ({Object.keys((selectedMcpTool.inputSchema.properties as Record<string, unknown>) || {}).join(', ') || 'no arguments'}).</p>
                )}
              </div>
            )}
          </>
        )}

        {kind === 'python' && (
          <div className="space-y-3">
            <div>
              <p className="text-xs text-surface-500 mb-1.5">Start from a working example. It fills the code, network allowlist, input fields and test data, then Test run proves it.</p>
              <div className="flex flex-wrap gap-2">
                {PYTHON_EXAMPLES.map((example) => (
                  <button key={example.label} type="button" onClick={() => applyPythonExample(example)} className="btn-secondary text-sm">
                    {example.label}
                  </button>
                ))}
              </div>
            </div>
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5" htmlFor="python-code">Python code</label>
              <textarea
                id="python-code"
                value={code}
                onChange={(e) => setCode(e.target.value)}
                rows={10}
                spellCheck={false}
                className="input-field font-mono text-sm"
                aria-label="Python code"
              />
              <p className="text-xs text-surface-500 mt-1">Define run(params) and return a JSON value, or set result. params holds the tool arguments from the schema below.</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <label className="text-xs text-surface-400">
                Sandbox
                <select aria-label="Sandbox provider" value={sandboxProvider} onChange={(e) => setSandboxProvider(e.target.value)} className="input-field ml-2">
                  <option value="auto">Auto (Monty, no key)</option>
                  <option value="monty">Monty (subset, no key)</option>
                  <option value="microsandbox">Microsandbox (KVM, self-host)</option>
                  <option value="docker_gvisor">Docker + gVisor (self-host)</option>
                  <option value="pyodide">Pyodide tier (capability-limited)</option>
                  <option value="browser_pyodide">Browser Pyodide (test only, your tab)</option>
                </select>
              </label>
              <label className="text-xs text-surface-400">
                Network
                <select aria-label="Network" value={network} onChange={(e) => setNetwork(e.target.value)} className="input-field ml-2">
                  <option value="off">Off</option>
                  <option value="allowlist">Allowlist</option>
                </select>
              </label>
              {network === 'allowlist' && (
                <>
                  <input type="text" value={allowlist} onChange={(e) => setAllowlist(e.target.value)} placeholder="api.example.com, data.example.org" aria-label="Network allowlist" className="input-field flex-1 min-w-[200px]" />
                  <button type="button" onClick={fillAllowlistFromCode} className="btn-secondary text-sm" title="Read the https hosts from the code above">
                    Fill from code
                  </button>
                </>
              )}
            </div>
            {sandboxStatus && (
              <p className="text-xs text-surface-500">
                {sandboxStatus.selected
                  ? `Auto picks ${sandboxStatus.selected} on this host.`
                  : 'No sandbox provider is available on this host yet. The tool saves, but runs refuse until one is ready. The pyodide tier only runs when you pick it explicitly.'}
              </p>
            )}
            <div>
              <label className="block text-sm font-medium text-surface-300 mb-1.5" htmlFor="python-test-args">Test arguments (JSON)</label>
              <div className="flex gap-2">
                <input id="python-test-args" type="text" value={testArgs} onChange={(e) => setTestArgs(e.target.value)} className="input-field font-mono text-sm flex-1" />
                <button type="button" onClick={runPythonTest} disabled={testing} className="btn-secondary">
                  {testing ? 'Running…' : 'Test run'}
                </button>
              </div>
              {testResult && (
                <pre className="mt-2 text-xs bg-surface-900/70 border border-surface-700 rounded-lg p-3 overflow-x-auto whitespace-pre-wrap" aria-label="Test result">{testResult}</pre>
              )}
            </div>
          </div>
        )}

        {/* Input schema builder: the field builder is the only path by
            default. Raw JSON is an Advanced option, not a second front
            door. */}
        <div>
          <div className="flex items-center justify-between mb-1.5">
            <label className="block text-sm font-medium text-surface-300">Input schema</label>
            {showAdvanced && (
              <button
                type="button"
                onClick={() => {
                  if (!rawJson) {
                    // Entering raw JSON seeds the textarea from the
                    // builder's current fields.
                    setRawSchema(JSON.stringify(fieldsToSchema(fields), null, 2))
                  } else {
                    // Leaving raw JSON parses it back into the builder,
                    // so edits made in JSON are not lost.
                    try {
                      const parsed: unknown = JSON.parse(rawSchema || '{}')
                      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
                        setFields(schemaToFields(parsed as Record<string, unknown>))
                      }
                    } catch {
                      // Invalid JSON stays in the textarea; the submit
                      // validation reports it.
                    }
                  }
                  setRawJson(!rawJson)
                }}
                className="text-xs text-primary-400 hover:underline"
              >
                {rawJson ? 'Use field builder' : 'Advanced: edit JSON'}
              </button>
            )}
          </div>
          {kind === 'mcp' && selectedMcpTool?.inputSchema ? (
            <p className="text-xs text-surface-500">The schema comes from the MCP server tool and is shown above. No need to define it here.</p>
          ) : rawJson ? (
            <textarea
              value={rawSchema}
              onChange={(e) => setRawSchema(e.target.value)}
              rows={6}
              className="input-field font-mono text-sm"
              aria-label="Input schema JSON"
            />
          ) : (
            <>
              {fields.map((f, i) => (
                <div key={i} className="flex flex-wrap gap-2 mb-2 items-center">
                  <input type="text" placeholder="field name" aria-label="Field name" value={f.name} onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} className="input-field flex-1 min-w-[120px]" />
                  <select value={f.type} aria-label="Field type" onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, type: e.target.value } : x)))} className="input-field w-[110px]">
                    {FIELD_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
                  </select>
                  <label className="flex items-center gap-1 text-xs text-surface-300">
                    <input type="checkbox" checked={f.required} onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, required: e.target.checked } : x)))} /> required
                  </label>
                  <input type="text" placeholder="description" aria-label="Field description" value={f.description} onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, description: e.target.value } : x)))} className="input-field flex-1 min-w-[140px]" />
                  <button type="button" onClick={() => setFields(fields.filter((_, j) => j !== i))} className="btn-secondary px-3" aria-label="Remove field">×</button>
                </div>
              ))}
              <button type="button" onClick={addField} className="btn-secondary text-sm">+ Add field</button>
              <p className="text-xs text-surface-500 mt-1.5">These become the arguments the model must pass. The URL template can reference them as {'{name}'}.</p>
            </>
          )}
        </div>

        {/* Visible retry policy: bounded, transient only, writes
            never auto-retry whatever is picked here. */}
        <div>
          <label className="block text-sm font-medium text-surface-300 mb-1.5">Retry policy</label>
          <div className="flex flex-wrap gap-2 items-center">
            <label className="text-xs text-surface-400">
              Max retries
              <select
                aria-label="Max retries"
                value={maxRetries}
                onChange={(e) => setMaxRetries(e.target.value)}
                className="input-field w-[90px] ml-2"
              >
                {[0, 1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </label>
            <label className="text-xs text-surface-400">
              Backoff seconds
              <input
                aria-label="Backoff seconds"
                type="number" min={0} max={30} step={0.5}
                value={backoffSeconds}
                onChange={(e) => setBackoffSeconds(e.target.value)}
                className="input-field w-[90px] ml-2"
              />
            </label>
          </div>
          <p className="text-xs text-surface-500 mt-1.5">
            Only transient failures retry (429, 5xx, timeout), with exponential
            backoff, full jitter and Retry-After honoured, capped at 30s.
            Write tools never auto-retry: a timeout after commit would double-send.
          </p>
        </div>

        {design && <FunctionDesignPanel design={design} title="Function design preview" />}
      </div>
    </CreateModal>
  )
}
