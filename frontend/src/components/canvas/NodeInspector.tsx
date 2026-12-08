import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { getApiBaseUrl } from '@/utils/runtimeEnv'
import { useCanvasStore } from '@/stores/canvas'
import { normalizeSwitchCases } from '@/utils/switchCases'
import type { NodeTypeEntry } from '@/types/canvas'
import CanvasHelp from '@/components/canvas/CanvasHelp'
import { CRON_PRESETS } from '@/components/cronPresets'
import { getProviderLabel, type ProviderConfig } from '@/components/providers/types'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'


interface RefOption {
  id: string
  name: string
  hint?: string
}

interface McpServerRow {
  id: string
  name: string
  enabled?: boolean
  tools?: { name: string; description?: string }[] | null
}

/** Ref-id fields get a picker instead of a raw text box. */
const REF_PICKERS: Record<string, 'agent' | 'team' | 'tool' | 'prompt' | 'workflow' | 'orchestrator'> = {
  agent_id: 'agent',
  team_id: 'team',
  tool_id: 'tool',
  prompt_id: 'prompt',
  workflow_id: 'workflow',
  orchestrator_id: 'orchestrator',
}

function useRefOptions(wsId: string | undefined) {
  const agents = useQuery({
    queryKey: keys.canvasAgents(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const teams = useQuery({
    queryKey: keys.canvasTeams(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/teams`).then((r) => r.data),
    enabled: !!wsId,
  })
  const tools = useQuery({
    queryKey: keys.canvasTools(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/tools`).then((r) => r.data),
    enabled: !!wsId,
  })
  const mcpServers = useQuery({
    queryKey: keys.canvasMcpServers(wsId),
    queryFn: () => api.get<McpServerRow[]>(`/workspaces/${wsId}/mcp-servers`).then((r) => r.data),
    enabled: !!wsId,
  })
  const prompts = useQuery({
    queryKey: keys.canvasPrompts(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/prompts`).then((r) => r.data),
    enabled: !!wsId,
  })
  const workflows = useQuery({
    queryKey: keys.canvasWorkflows(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/workflows/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const orchestrators = useQuery({
    queryKey: keys.canvasOrchestrators(wsId),
    queryFn: () => api.get<{ id: string; name: string }[]>(`/workspaces/${wsId}/orchestrators`).then((r) => r.data),
    enabled: !!wsId,
  })

  return useMemo(() => {
    const list = (rows: unknown): RefOption[] =>
      Array.isArray(rows)
        ? rows.filter((r): r is { id: string; name: string } => !!r && typeof r.id === 'string' && typeof r.name === 'string')
        : []
    const toolOptions: RefOption[] = list(tools.data)
    for (const server of Array.isArray(mcpServers.data) ? mcpServers.data : []) {
      if (server.enabled === false) continue
      for (const t of server.tools || []) {
        if (!t?.name) continue
        toolOptions.push({ id: `mcp:${server.id}:${t.name}`, name: t.name, hint: server.name })
      }
    }
    return {
      agent: list(agents.data),
      team: list(teams.data),
      tool: toolOptions,
      prompt: list(prompts.data),
      workflow: list(workflows.data),
      orchestrator: list(orchestrators.data),
    } satisfies Record<string, RefOption[]>
  }, [agents.data, teams.data, tools.data, mcpServers.data, prompts.data, workflows.data, orchestrators.data])
}

function isComplexSchema(prop: Record<string, unknown>): boolean {
  const t = prop.type
  return t === 'object' || t === 'array' || (!t && typeof prop.properties === 'object')
}

/** One config field, rendered from the registry JSON Schema. */
function SchemaField({
  fieldKey,
  prop,
  value,
  onChange,
  options,
}: {
  fieldKey: string
  prop: Record<string, unknown>
  value: unknown
  onChange: (value: unknown) => void
  options: RefOption[]
}) {
  const label = fieldKey.replace(/_/g, ' ')
  const description = typeof prop.description === 'string' ? prop.description : ''
  const pickerKind = REF_PICKERS[fieldKey]

  if (pickerKind) {
    const current = typeof value === 'string' ? value : ''
    const found = options.some((o) => o.id === current)
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <select
          value={found ? current : ''}
          onChange={(e) => onChange(e.target.value || undefined)}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        >
          <option value="">Pick a {pickerKind}…</option>
          {options.map((o) => (
            <option key={o.id} value={o.id}>
              {o.hint ? `${o.name} (${o.hint})` : o.name}
            </option>
          ))}
          {current && !found && <option value={current}>{current} (not found)</option>}
        </select>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (Array.isArray(prop.enum)) {
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <select
          value={typeof value === 'string' ? value : ''}
          onChange={(e) => onChange(e.target.value || undefined)}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        >
          <option value="">—</option>
          {(prop.enum as unknown[]).map((v) => (
            <option key={String(v)} value={String(v)}>
              {String(v)}
            </option>
          ))}
        </select>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (prop.type === 'boolean') {
    return (
      <label className="flex items-center gap-2 text-sm text-surface-300">
        <input
          type="checkbox"
          checked={value === true}
          onChange={(e) => onChange(e.target.checked || undefined)}
          className="accent-primary-500"
          data-testid={`inspector-field-${fieldKey}`}
        />
        <span className="capitalize">{label}</span>
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (prop.type === 'integer' || prop.type === 'number') {
    return (
      <label className="block">
        <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
        <input
          type="number"
          value={typeof value === 'number' ? value : ''}
          onChange={(e) => {
            const v = e.target.value === '' ? undefined : Number(e.target.value)
            onChange(Number.isNaN(v as number) ? undefined : v)
          }}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid={`inspector-field-${fieldKey}`}
        />
        {description && <span className="text-[11px] text-surface-500">{description}</span>}
      </label>
    )
  }

  if (isComplexSchema(prop)) {
    return (
      <JsonField
        fieldKey={fieldKey}
        label={label}
        description={description}
        value={value}
        onChange={onChange}
        placeholder={
          prop.type === 'array' ? '[{"label": "approved", "expression": "..."}]' : '{}'
        }
      />
    )
  }

  return (
    <label className="block">
      <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
      <input
        type="text"
        value={typeof value === 'string' ? value : ''}
        onChange={(e) => onChange(e.target.value || undefined)}
        placeholder={description || label}
        className="input-field w-full mt-1 py-1.5 text-sm"
        data-testid={`inspector-field-${fieldKey}`}
      />
      {description && <span className="text-[11px] text-surface-500">{description}</span>}
    </label>
  )
}

function JsonField({
  fieldKey,
  label,
  description,
  value,
  onChange,
  placeholder = '{}',
}: {
  fieldKey: string
  label: string
  description: string
  value: unknown
  onChange: (value: unknown) => void
  placeholder?: string
}) {
  const [text, setText] = useState(() =>
    value === undefined ? '' : JSON.stringify(value, null, 2),
  )
  const [error, setError] = useState<string | null>(null)
  return (
    <label className="block">
      <span className="text-xs font-medium text-surface-300 capitalize">{label}</span>
      <textarea
        value={text}
        rows={3}
        onChange={(e) => {
          setText(e.target.value)
          if (e.target.value.trim() === '') {
            setError(null)
            onChange(undefined)
            return
          }
          try {
            onChange(JSON.parse(e.target.value))
            setError(null)
          } catch {
            setError('Not valid JSON yet')
          }
        }}
        placeholder={placeholder}
        className={cn('input-field w-full mt-1 py-1.5 text-sm font-mono', error && 'border-red-500/60')}
        data-testid={`inspector-field-${fieldKey}`}
      />
      {error ? (
        <span className="text-[11px] text-red-400">{error}</span>
      ) : (
        description && <span className="text-[11px] text-surface-500">{description}</span>
      )}
    </label>
  )
}

/** C3 sub-node slots for an agent node: model, memory, tools. Config
    slots on the node, not graph nodes. An unset slot means the agent
    row's own value; the engine resolves the default at run time. */
function AgentSubSlots({
  config,
  setField,
  toolOptions,
  providers,
  focusSlot,
}: {
  config: Record<string, unknown>
  setField: (key: string, value: unknown) => void
  toolOptions: RefOption[]
  providers: ProviderConfig[]
  focusSlot: 'model' | 'memory' | 'tools' | null
}) {
  const modelRef = useRef<HTMLDivElement>(null)
  const memoryRef = useRef<HTMLDivElement>(null)
  const toolsRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const target =
      focusSlot === 'model' ? modelRef : focusSlot === 'memory' ? memoryRef : focusSlot === 'tools' ? toolsRef : null
    target?.current?.scrollIntoView({ block: 'nearest' })
  }, [focusSlot])

  const override = (config.model_override || {}) as Record<string, unknown>
  const memory = (config.memory || {}) as Record<string, unknown>
  const toolIds = Array.isArray(config.tool_ids) ? (config.tool_ids as string[]) : undefined

  const setOverride = (patch: Record<string, unknown>) => {
    const next = { ...override, ...patch }
    for (const k of Object.keys(next)) if (next[k] === undefined || next[k] === '') delete next[k]
    setField('model_override', Object.keys(next).length > 0 ? next : undefined)
  }
  const setMemory = (patch: Record<string, unknown>) => {
    const next = { ...memory, ...patch }
    for (const k of Object.keys(next)) if (next[k] === undefined || next[k] === '') delete next[k]
    setField('memory', Object.keys(next).length > 0 ? next : undefined)
  }
  const setToolIds = (next: string[] | undefined) => setField('tool_ids', next)

  const provider = typeof override.provider === 'string' ? override.provider : ''
  const providerRow = providers.find((p) => p.provider === provider)
  const sectionRing = (key: 'model' | 'memory' | 'tools') =>
    focusSlot === key ? 'rounded-lg ring-1 ring-primary-400 p-2 -m-2' : ''

  return (
    <div className="space-y-4">
      <div ref={modelRef} className={cn('space-y-2', sectionRing('model'))}>
        <p className="text-xs font-medium text-surface-300">Model</p>
        {providers.length === 0 ? (
          <p className="text-[11px] text-surface-500">
            No provider configured yet - add a key in{' '}
            <Link to="/providers" className="text-primary-400 hover:text-primary-300">Providers</Link>.
          </p>
        ) : (
          <>
            <select
              value={provider}
              onChange={(e) => setOverride({ provider: e.target.value || undefined })}
              className="input-field w-full py-1.5 text-sm"
              data-testid="inspector-subslot-model-provider"
              aria-label="Model provider"
            >
              <option value="">Agent default</option>
              {providers.map((p) => (
                <option key={p.provider} value={p.provider} disabled={!p.is_configured}>
                  {getProviderLabel(p.provider)}
                  {p.is_configured ? '' : ' (no key)'}
                </option>
              ))}
            </select>
            {!providerRow?.is_configured && provider !== '' && (
              <p className="text-[11px] text-surface-500">
                This provider has no key - add one in{' '}
                <Link to="/providers" className="text-primary-400 hover:text-primary-300">Providers</Link>.
              </p>
            )}
            <input
              type="text"
              value={typeof override.model === 'string' ? override.model : ''}
              onChange={(e) => setOverride({ model: e.target.value || undefined })}
              placeholder={providerRow?.default_model || 'Model name'}
              className="input-field w-full py-1.5 text-sm"
              data-testid="inspector-subslot-model-name"
              aria-label="Model name"
            />
          </>
        )}
      </div>

      <div ref={memoryRef} className={cn('space-y-2', sectionRing('memory'))}>
        <p className="text-xs font-medium text-surface-300">Memory</p>
        <div className="flex flex-col gap-1.5" role="radiogroup" aria-label="Memory mode">
          {(['', 'session', 'workspace', 'off'] as const).map((mode) => (
            <label key={mode || 'default'} className="flex items-center gap-2 text-sm text-surface-300">
              <input
                type="radio"
                name={`memory-mode-${mode}`}
                checked={(typeof memory.mode === 'string' ? memory.mode : '') === mode}
                onChange={() => setMemory({ mode: mode || undefined })}
                className="accent-primary-500"
                data-testid={`inspector-subslot-memory-mode-${mode || 'default'}`}
              />
              <span>{mode === '' ? 'Agent default' : mode === 'off' ? 'Off (no history, no store)' : mode}</span>
            </label>
          ))}
        </div>
        <label className="block">
          <span className="text-xs text-surface-500">Max turns</span>
          <input
            type="number"
            min={1}
            max={50}
            value={typeof memory.max_turns === 'number' ? memory.max_turns : ''}
            onChange={(e) => {
              const v = e.target.value === '' ? undefined : Number(e.target.value)
              setMemory({ max_turns: v === undefined || Number.isNaN(v) ? undefined : v })
            }}
            placeholder="10"
            className="input-field w-full mt-1 py-1.5 text-sm"
            data-testid="inspector-subslot-memory-max-turns"
          />
        </label>
        <label className="flex items-center gap-2 text-sm text-surface-300">
          <input
            type="checkbox"
            checked={memory.use_summaries !== false}
            onChange={(e) => setMemory({ use_summaries: e.target.checked })}
            className="accent-primary-500"
            data-testid="inspector-subslot-memory-use-summaries"
          />
          <span>Use summaries</span>
        </label>
      </div>

      <div ref={toolsRef} className={cn('space-y-2', sectionRing('tools'))}>
        <div className="flex items-center justify-between">
          <p className="text-xs font-medium text-surface-300">Tools</p>
          {toolIds !== undefined && (
            <button
              type="button"
              onClick={() => setToolIds(undefined)}
              className="text-[11px] text-primary-400 hover:text-primary-300"
              data-testid="inspector-subslot-tools-default"
            >
              Use agent default
            </button>
          )}
        </div>
        {toolIds === undefined && (
          <p className="text-[11px] text-surface-500">Uses the agent&apos;s tools. Pick tools below to override.</p>
        )}
        {toolIds !== undefined && toolIds.length === 0 && (
          <p className="text-[11px] text-surface-500">No tools in this node - the agent runs without tools.</p>
        )}
        <div className="space-y-1.5 max-h-48 overflow-y-auto">
          {toolOptions.map((t) => {
            const checked = toolIds !== undefined && toolIds.includes(t.id)
            return (
              <label key={t.id} className="flex items-center gap-2 text-sm text-surface-300">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(e) => {
                    const base = toolIds ?? []
                    setToolIds(
                      e.target.checked ? [...base, t.id] : base.filter((x) => x !== t.id),
                    )
                  }}
                  className="accent-primary-500"
                  data-testid={`inspector-subslot-tool-${t.id}`}
                />
                <span className="truncate" title={t.hint ? `${t.name} (${t.hint})` : t.name}>
                  {t.hint ? `${t.name} (${t.hint})` : t.name}
                </span>
              </label>
            )
          })}
          {(toolIds || [])
            .filter((id) => !toolOptions.some((o) => o.id === id))
            .map((id) => (
              <p key={id} className="text-xs text-red-300">
                {id} (not found - deleted or disabled)
              </p>
            ))}
        </div>
      </div>
    </div>
  )
}

/** The rest of the agent node's config: behind the Advanced section,
    not in the primary view. */
const AGENT_ADVANCED_FIELDS = new Set([
  'store_memory', 'max_tokens_per_call', 'router', 'scenarios', 'tools_requiring_approval',
])

/** Agent node inspector: agent + input up front, the rest behind
    Advanced. The input offers one-click fills from the trigger or
    the previous node's output instead of a bare template box. */
function AgentNodeFields({
  node,
  config,
  setField,
  props,
  options,
  providers,
  focusSlot,
  workflow,
}: {
  node: import('@/types/canvas').CanvasNode
  config: Record<string, unknown>
  setField: (key: string, value: unknown) => void
  props: Record<string, Record<string, unknown>>
  options: Record<string, RefOption[]>
  providers: ProviderConfig[]
  focusSlot: 'model' | 'memory' | 'tools' | null
  workflow: WorkflowSummary
}) {
  const nodes = useCanvasStore((s) => s.nodes)
  const edges = useCanvasStore((s) => s.edges)
  // Open Advanced on first sight when something is already set there,
  // so an existing config is never hidden behind a closed section.
  const [advancedOpen, setAdvancedOpen] = useState(() => {
    if (config.model_override !== undefined || config.memory !== undefined || config.tool_ids !== undefined) return true
    return [...AGENT_ADVANCED_FIELDS].some((k) => config[k] !== undefined)
  })

  const inputValue = typeof config.input === 'string' ? config.input : ''
  const triggerType = (workflow.trigger_type || 'manual').toLowerCase()
  const formFields = workflow.trigger_config?.fields || []
  const prefillOptions: { label: string; value: string }[] =
    triggerType === 'form' && formFields.length > 0
      ? formFields.map((f) => ({ label: `Trigger: ${f.name}`, value: `{{trigger.form.${f.name}}}` }))
      : [{ label: 'Trigger input', value: '{{trigger.input}}' }]
  for (const e of edges) {
    if (e.target !== node.id || e.source === 'trigger') continue
    const src = nodes.find((n) => n.id === e.source)
    if (src) prefillOptions.push({ label: `${src.data.name || src.id} output`, value: `{{${src.id}.response}}` })
  }

  return (
    <>
      {props.agent_id && (
        <SchemaField
          fieldKey="agent_id"
          prop={props.agent_id}
          value={config.agent_id}
          onChange={(v) => setField('agent_id', v)}
          options={options.agent || []}
        />
      )}
      {props.input && (
        <div>
          <SchemaField
            fieldKey="input"
            prop={props.input}
            value={config.input}
            onChange={(v) => setField('input', v)}
            options={[]}
          />
          {inputValue === '' && (
            <div className="flex flex-wrap gap-1.5 mt-1.5">
              <span className="text-[11px] text-surface-500 self-center">Fill from:</span>
              {prefillOptions.map((o) => (
                <button
                  key={o.value}
                  type="button"
                  onClick={() => setField('input', o.value)}
                  className="chip hover:bg-surface-700 text-[11px]"
                >
                  {o.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      <div className="rounded-lg border border-surface-700/50">
        <button
          type="button"
          onClick={() => setAdvancedOpen((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs font-medium text-surface-300"
          aria-expanded={advancedOpen}
          data-testid="inspector-advanced-toggle"
        >
          <span>Advanced: model, memory, approvals</span>
          <span>{advancedOpen ? '▾' : '▸'}</span>
        </button>
        {advancedOpen && (
          <div className="px-3 pb-3 pt-1 space-y-4">
            <AgentSubSlots
              config={config}
              setField={setField}
              toolOptions={options.tool}
              providers={providers}
              focusSlot={focusSlot}
            />
            {Object.entries(props)
              .filter(([key]) => AGENT_ADVANCED_FIELDS.has(key))
              .map(([key, prop]) => (
                <SchemaField
                  key={key}
                  fieldKey={key}
                  prop={prop}
                  value={config[key]}
                  onChange={(v) => setField(key, v)}
                  options={options[REF_PICKERS[key]] || []}
                />
              ))}
          </div>
        )}
      </div>
    </>
  )
}

export interface FormField {
  name: string
  type?: string
  required?: boolean
  options?: string[]
}

export interface WorkflowSummary {
  id: string
  name: string
  status: string
  trigger_type?: string
  trigger_config?: { fields?: FormField[] } | null
  schedule_cron?: string
  schedule_timezone?: string
  version?: number
}

const TRIGGER_TYPES = ['manual', 'webhook', 'schedule', 'form'] as const
const FORM_FIELD_TYPES = ['text', 'number', 'email', 'textarea', 'select', 'checkbox'] as const

/**
 * Trigger settings in the workflow panel: type, form field builder,
 * cron editor with timezone, webhook URL (copy only), API curl.
 * The rotate button stays hidden until T11 (webhook token rotation)
 * lands; until then the URL is shown read-only.
 *
 * Exported for the workflow Overview tab, which shows the same
 * settings where the trigger badge already is.
 */
export function TriggerSettings({ wsId, workflow }: { wsId: string; workflow: WorkflowSummary }) {
  const qc = useQueryClient()
  const [copied, setCopied] = useState<string | null>(null)
  const [webhookPath, setWebhookPath] = useState<string | null>(null)
  const [type, setType] = useState((workflow.trigger_type || 'manual').toLowerCase())
  const [fields, setFields] = useState<FormField[]>(
    (workflow.trigger_config?.fields || []).map((f) => ({ ...f, type: f.type || 'text' })),
  )
  const [cron, setCron] = useState(workflow.schedule_cron || '')
  const [timezone, setTimezone] = useState(workflow.schedule_timezone || 'UTC')
  const [fieldError, setFieldError] = useState<string | null>(null)

  // Reset the editor when a different workflow (or a saved change) lands.
  const sourceKey = JSON.stringify([
    workflow.id,
    workflow.trigger_type,
    workflow.trigger_config,
    workflow.schedule_cron,
    workflow.schedule_timezone,
  ])
  const syncedKey = useRef(sourceKey)
  useEffect(() => {
    if (syncedKey.current === sourceKey) return
    syncedKey.current = sourceKey
    setType((workflow.trigger_type || 'manual').toLowerCase())
    setFields((workflow.trigger_config?.fields || []).map((f) => ({ ...f, type: f.type || 'text' })))
    setCron(workflow.schedule_cron || '')
    setTimezone(workflow.schedule_timezone || 'UTC')
    setFieldError(null)
  }, [sourceKey, workflow])

  const getToken = useMutation({
    mutationFn: () =>
      api
        .get<{ webhook_path?: string }>(`/workspaces/${wsId}/workflows/${workflow.id}/webhook-token`)
        .then((r) => r.data),
    onSuccess: (data) => setWebhookPath(data.webhook_path || ''),
    onError: (err: unknown) => toast.error('Webhook URL', apiErrorMessage(err, 'Could not load webhook URL (Admin role required)')),
  })

  // The webhook token is Admin-only, so the button is only offered to
  // callers who can use it. While the check loads the button stays;
  // once it answers false the button is replaced by a note instead
  // of a 403 toast. Same gate as the canvas top bar.
  const { data: webhookAccess } = useQuery({
    queryKey: keys.webhookAccess(wsId, workflow.id),
    queryFn: () =>
      api
        .get<{ can_manage_webhook?: boolean }>(`/workspaces/${wsId}/workflows/${workflow.id}/webhook-access`)
        .then((r) => r.data),
    enabled: type === 'webhook',
    staleTime: 5 * 60_000,
  })
  const canManageWebhook = webhookAccess ? webhookAccess.can_manage_webhook !== false : true

  const saveTrigger = useMutation({
    mutationFn: (patch: Record<string, unknown>) =>
      api.patch(`/workspaces/${wsId}/workflows/${workflow.id}`, patch).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workflows(wsId) })
      toast.success('Trigger saved', 'The workflow trigger is updated.')
    },
    onError: (err: unknown) => toast.error('Could not save trigger', apiErrorMessage(err)),
  })

  const copy = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(key)
      setTimeout(() => setCopied(null), 1500)
    } catch {
      /* clipboard unavailable */
    }
  }

  const save = () => {
    const patch: Record<string, unknown> = { trigger_type: type }
    if (type === 'form') {
      const clean = fields
        .map((f) => ({ ...f, name: f.name.trim(), type: f.type || 'text' }))
        .filter((f) => f.name !== '')
      const names = clean.map((f) => f.name)
      if (new Set(names).size !== names.length) {
        setFieldError('Form field names must be unique.')
        return
      }
      for (const f of clean) {
        if (f.type === 'select' && !(f.options || []).some((o) => o.trim() !== '')) {
          setFieldError(`Select field '${f.name}' needs at least one option.`)
          return
        }
      }
      setFieldError(null)
      patch.trigger_config = {
        fields: clean.map((f) => ({
          name: f.name,
          type: f.type,
          required: !!f.required,
          ...(f.type === 'select'
            ? { options: (f.options || []).map((o) => o.trim()).filter((o) => o !== '') }
            : {}),
        })),
      }
    }
    if (type === 'schedule') {
      patch.schedule_cron = cron.trim()
      patch.schedule_timezone = timezone.trim() || 'UTC'
    }
    saveTrigger.mutate(patch)
  }

  const formUrl = `${window.location.origin}/workflows/${workflow.id}/form`
  const webhookUrl = webhookPath ? `${window.location.origin}${webhookPath}` : ''
  const curl = `curl -X POST ${getApiBaseUrl()}/workspaces/${wsId}/workflows/${workflow.id}/execute -H "Authorization: Bearer $AGENTOS_API_KEY" -H "Content-Type: application/json" -d '{"input_data": {}}'`

  return (
    <div className="space-y-3 border-t border-surface-800 pt-3">
      <h4 className="text-xs font-semibold uppercase tracking-wider text-surface-500">Trigger</h4>
      <label className="block">
        <span className="text-xs font-medium text-surface-300">Type</span>
        <select
          value={type}
          onChange={(e) => setType(e.target.value)}
          className="input-field w-full mt-1 py-1.5 text-sm"
          data-testid="trigger-type-select"
        >
          {TRIGGER_TYPES.map((t) => (
            <option key={t} value={t}>
              {t}
            </option>
          ))}
        </select>
      </label>

      {type === 'form' && (
        <div className="space-y-2">
          <p className="text-xs text-surface-500">
            Public form at <span className="font-mono text-surface-300 break-all">{formUrl}</span> — no login
            needed to submit.
          </p>
          <div className="flex gap-2">
            <button type="button" onClick={() => copy('form-url', formUrl)} className="btn-secondary text-xs py-1 px-2">
              {copied === 'form-url' ? '✓ Copied' : 'Copy form URL'}
            </button>
            <a href={formUrl} target="_blank" rel="noreferrer" className="btn-secondary text-xs py-1 px-2">
              Open form
            </a>
          </div>
          {fields.map((f, i) => (
            <div key={i} className="rounded-lg border border-surface-700/50 bg-surface-800/50 p-2 space-y-2">
              <div className="flex gap-2">
                <input
                  type="text"
                  value={f.name}
                  onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))}
                  placeholder="Field name"
                  className="input-field flex-1 min-w-0 py-1 text-sm"
                  aria-label="Field name"
                />
                <button
                  type="button"
                  onClick={() => setFields(fields.filter((_, j) => j !== i))}
                  className="text-surface-400 hover:text-red-300 text-sm px-1"
                  aria-label="Remove field"
                >
                  ✕
                </button>
              </div>
              <div className="flex gap-2 items-center">
                <select
                  value={f.type}
                  onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, type: e.target.value } : x)))}
                  className="input-field flex-1 min-w-0 py-1 text-sm"
                  aria-label="Field type"
                >
                  {FORM_FIELD_TYPES.map((t) => (
                    <option key={t} value={t}>
                      {t}
                    </option>
                  ))}
                </select>
                <label className="flex items-center gap-1 text-xs text-surface-300 whitespace-nowrap">
                  <input
                    type="checkbox"
                    checked={!!f.required}
                    onChange={(e) => setFields(fields.map((x, j) => (j === i ? { ...x, required: e.target.checked } : x)))}
                  />
                  Required
                </label>
              </div>
              {f.type === 'select' && (
                <input
                  type="text"
                  value={(f.options || []).join(', ')}
                  onChange={(e) =>
                    setFields(fields.map((x, j) => (j === i ? { ...x, options: e.target.value.split(',') } : x)))
                  }
                  placeholder="Options, comma separated"
                  className="input-field w-full py-1 text-sm"
                  aria-label="Select options"
                />
              )}
            </div>
          ))}
          <button
            type="button"
            onClick={() => setFields([...fields, { name: '', type: 'text', required: false }])}
            className="btn-secondary text-xs py-1 px-2"
          >
            + Add field
          </button>
          {fieldError && <p className="text-xs text-red-400">{fieldError}</p>}
        </div>
      )}

      {type === 'schedule' && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2">
            {CRON_PRESETS.map((p) => (
              <button
                key={p.cron}
                type="button"
                onClick={() => setCron(p.cron)}
                className="chip hover:bg-surface-700"
              >
                {p.label}
              </button>
            ))}
          </div>
          <label className="block">
            <span className="text-xs font-medium text-surface-300">Custom cron (advanced)</span>
            <input
              type="text"
              value={cron}
              onChange={(e) => setCron(e.target.value)}
              placeholder="0 9 * * *"
              className="input-field w-full mt-1 py-1.5 text-sm font-mono"
              aria-label="Cron expression"
            />
          </label>
          <label className="block">
            <span className="text-xs font-medium text-surface-300">Timezone</span>
            <input
              type="text"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              placeholder="UTC"
              className="input-field w-full mt-1 py-1.5 text-sm"
              aria-label="Timezone"
            />
          </label>
        </div>
      )}

      {type === 'webhook' && (
        <div className="space-y-2">
          {webhookUrl ? (
            <>
              <p className="text-xs text-surface-500 break-all font-mono">{webhookUrl}</p>
              <p className="text-xs text-surface-500">
                Same URL with <code className="font-mono">?test=1</code> fires a test run (works for drafts too).
              </p>
              <button type="button" onClick={() => copy('webhook-url', webhookUrl)} className="btn-secondary text-xs py-1 px-2">
                {copied === 'webhook-url' ? '✓ Copied' : 'Copy URL'}
              </button>
            </>
          ) : canManageWebhook ? (
            <button
              type="button"
              onClick={() => getToken.mutate()}
              disabled={getToken.isPending}
              className="btn-secondary text-xs py-1 px-2"
            >
              {getToken.isPending ? 'Generating…' : 'Get webhook URL'}
            </button>
          ) : (
            <p className="text-xs text-surface-500">Webhook URL needs a workspace Admin.</p>
          )}
        </div>
      )}

      {type === 'manual' && (
        <button type="button" onClick={() => copy('curl', curl)} className="btn-secondary text-xs py-1 px-2" title={curl}>
          {copied === 'curl' ? '✓ Copied' : 'Copy API curl'}
        </button>
      )}

      <button
        type="button"
        onClick={save}
        disabled={saveTrigger.isPending}
        className="btn-primary text-xs py-1.5 px-3 w-full"
        data-testid="trigger-save"
      >
        {saveTrigger.isPending ? 'Saving…' : 'Save trigger'}
      </button>
    </div>
  )
}

/** Single-node re-run with an optional input override. Owns its
    textarea state so switching nodes clears the draft; keyed by node
    id by the caller. The override is a JSON object that replaces the
    node's input for the re-run (the backend's runSingleNode
    inputOverride); empty means the original input, as before. */
function RerunNodeBox({
  nodeId,
  rerunning,
  onRerunNode,
}: {
  nodeId: string
  rerunning: boolean
  onRerunNode: (nodeId: string, inputOverride?: Record<string, unknown> | null) => void
}) {
  const [overrideText, setOverrideText] = useState('')
  const [overrideError, setOverrideError] = useState<string | null>(null)
  const rerun = () => {
    const text = overrideText.trim()
    if (!text) {
      onRerunNode(nodeId)
      return
    }
    try {
      const parsed: unknown = JSON.parse(text)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setOverrideError('Override must be a JSON object.')
        return
      }
      setOverrideError(null)
      onRerunNode(nodeId, parsed as Record<string, unknown>)
    } catch {
      setOverrideError('Override is not valid JSON.')
    }
  }
  return (
    <div className="space-y-2">
      <label className="block">
        <span className="text-xs font-medium text-surface-300">Input override (optional JSON)</span>
        <textarea
          value={overrideText}
          onChange={(e) => setOverrideText(e.target.value)}
          placeholder='{"key": "value"} — replaces this node’s input for the re-run'
          rows={2}
          className="input-field w-full mt-1 py-1.5 text-sm font-mono"
          data-testid="inspector-rerun-input-override"
        />
      </label>
      {overrideError && <p className="text-xs text-red-400">{overrideError}</p>}
      <button
        type="button"
        onClick={rerun}
        disabled={rerunning}
        className="btn-secondary text-xs py-1.5 px-3 disabled:opacity-40"
        data-testid="inspector-rerun-node"
      >
        {rerunning ? 'Re-running…' : 'Re-run this node'}
      </button>
    </div>
  )
}

/**
 * Right inspector: the selected node's fields, generated from the
 * registry config_schema, or the workflow settings when nothing is
 * selected.
 */
export default function NodeInspector({
  wsId,
  nodeTypes,
  workflow,
  runExecution,
  onRerunNode,
  rerunningNodeId,
  pinnedOutputs,
  onPinNode,
  onUnpinNode,
  overlayOpen = true,
  onCloseOverlay,
}: {
  wsId: string
  nodeTypes: NodeTypeEntry[]
  workflow: WorkflowSummary
  /** Finished watched run (C7): enables re-run and pin actions. */
  runExecution?: import('@/services/graphql').CanvasExecution | null
  onRerunNode?: (nodeId: string, inputOverride?: Record<string, unknown> | null) => void
  rerunningNodeId?: string | null
  pinnedOutputs?: Record<string, unknown>
  onPinNode?: (nodeId: string, output: unknown) => void
  onUnpinNode?: (nodeId: string) => void
  /** Below lg the inspector floats over the canvas instead of sitting
      beside it (otherwise palette + inspector leave the canvas pane
      zero width). The parent toggles this; only applies below lg. */
  overlayOpen?: boolean
  /** Close the overlay below lg. */
  onCloseOverlay?: () => void
}) {
  const selectedNodeId = useCanvasStore((s) => s.selectedNodeId)
  const selectedSubSlot = useCanvasStore((s) => s.selectedSubSlot)
  const nodes = useCanvasStore((s) => s.nodes)
  const updateNode = useCanvasStore((s) => s.updateNode)
  const options = useRefOptions(wsId)
  const [tab, setTab] = useState<'inspector' | 'help'>('inspector')

  const tabs = (
    <div className="flex gap-1 rounded-lg border border-surface-700/50 bg-surface-800/50 p-1" role="tablist" aria-label="Inspector panels">
      <button
        type="button"
        role="tab"
        aria-selected={tab === 'inspector'}
        onClick={() => setTab('inspector')}
        className={cn(
          'flex-1 rounded-md px-2 py-1 text-xs font-medium transition-colors',
          tab === 'inspector' ? 'bg-surface-700 text-white' : 'text-surface-400 hover:text-surface-200',
        )}
      >
        Inspector
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={tab === 'help'}
        onClick={() => setTab('help')}
        data-testid="inspector-help-tab"
        className={cn(
          'flex-1 rounded-md px-2 py-1 text-xs font-medium transition-colors',
          tab === 'help' ? 'bg-surface-700 text-white' : 'text-surface-400 hover:text-surface-200',
        )}
      >
        How this works
      </button>
      {onCloseOverlay && (
        <button
          type="button"
          onClick={onCloseOverlay}
          className="lg:hidden text-surface-400 hover:text-white text-xs shrink-0 px-1.5"
          aria-label="Close inspector"
        >
          ✕
        </button>
      )}
    </div>
  )

  // Hooks must all run before any early return below: the providers
  // query used to sit after the help-tab return, so flipping to
  // "How this works" changed the hook count and React threw error
  // #300, taking the whole canvas down with it.
  const providersQuery = useQuery({
    queryKey: keys.canvasProviders,
    queryFn: () => api.get<ProviderConfig[]>('/mcp/providers').then((r) => r.data),
  })
  const providers = Array.isArray(providersQuery.data) ? providersQuery.data : []

  // Below lg the panel is an overlay over the canvas pane, not a flex
  // sibling: side by side with the palette it leaves the pane zero
  // width at 375/768px and under one node at 1024px.
  const panelClass = cn(
    // V-P2-13: surface-600 keeps the panel edge visible in light mode,
    // where surface-800 is nearly white.
    'w-72 shrink-0 border-l border-surface-600 bg-surface-900/50 p-4 space-y-4 overflow-y-auto',
    'max-lg:absolute max-lg:inset-y-0 max-lg:right-0 max-lg:z-30 max-lg:shadow-2xl max-lg:bg-surface-900',
    // V-P1-9: from lg to 1400px the panel floats as an overlay instead
    // of squeezing the canvas. Below lg the responsive overlay above
    // owns it, so the rail only applies from lg up.
    'lg:max-[1400px]:absolute lg:max-[1400px]:inset-y-0 lg:max-[1400px]:right-0 lg:max-[1400px]:z-30 lg:max-[1400px]:shadow-2xl',
    !overlayOpen && 'max-lg:hidden',
  )

  if (tab === 'help') {
    return (
      <div className={panelClass}>
        {tabs}
        <CanvasHelp />
      </div>
    )
  }

  const node = nodes.find((n) => n.id === selectedNodeId)

  if (!node || node.id === 'trigger') {
    return (
      <div className={panelClass}>
        {tabs}
        <h3 className="font-medium text-sm">Workflow</h3>
        <div className="space-y-2 text-sm">
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Name</span>
            <span className="font-medium truncate">{workflow.name}</span>
          </div>
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Status</span>
            <span className="font-medium">{workflow.status}</span>
          </div>
          <div className="flex justify-between gap-2">
            <span className="text-surface-500">Trigger</span>
            <span className="font-medium">{workflow.trigger_type || 'manual'}</span>
          </div>
          {workflow.version != null && (
            <div className="flex justify-between gap-2">
              <span className="text-surface-500">Version</span>
              <span className="font-medium">v{workflow.version}</span>
            </div>
          )}
        </div>
        <p className="text-xs text-surface-500">
          Select a node on the canvas to edit it. Drag nodes from the palette, connect output dots to input dots.
        </p>
        <TriggerSettings wsId={wsId} workflow={workflow} />
      </div>
    )
  }

  const entry = nodeTypes.find((t) => t.type === node.data.nodeType)
  const props = entry?.config_schema.properties || {}
  const errors = node.data.errors || []
  const config = node.data.config || {}

  const setField = (key: string, value: unknown) => {
    // Switch cases are free-form JSON in the field but the card, the
    // client validator and the backend all expect an array. An object
    // here used to crash the card render, so normalize it on the way
    // in; the stored config is always the array form.
    if (key === 'cases') value = normalizeSwitchCases(value)
    const next = { ...config }
    if (value === undefined) delete next[key]
    else next[key] = value
    updateNode(node.id, { config: next })
  }

  return (
    <div className={panelClass}>
      {tabs}
      <div>
        <p className="text-[10px] font-semibold uppercase tracking-wider text-surface-500">
          {entry?.label || node.data.nodeType}
        </p>
        <input
          type="text"
          value={node.data.name}
          onChange={(e) => updateNode(node.id, { name: e.target.value })}
          className="input-field w-full mt-1 py-1.5 text-sm font-medium"
          aria-label="Node name"
          data-testid="inspector-node-name"
        />
      </div>

      {errors.length > 0 && (
        <div className="rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2">
          {errors.map((e) => (
            <p key={e} className="text-xs text-red-300">
              {e}
            </p>
          ))}
        </div>
      )}

      {Object.keys(props).length === 0 && node.data.nodeType !== 'agent' && (
        <p className="text-xs text-surface-500">This node type has no configurable fields.</p>
      )}
      {node.data.nodeType === 'agent' ? (
        <AgentNodeFields
          node={node}
          config={config}
          setField={setField}
          props={props as Record<string, Record<string, unknown>>}
          options={options}
          providers={providers}
          focusSlot={selectedSubSlot}
          workflow={workflow}
        />
      ) : (
        Object.entries(props).map(([key, prop]) => (
          <SchemaField
            key={key}
            fieldKey={key}
            prop={prop as Record<string, unknown>}
            value={config[key]}
            onChange={(v) => setField(key, v)}
            options={options[REF_PICKERS[key]] || []}
          />
        ))
      )}

      {/* C7: last run for this node, from the finished watched run. */}
      {runExecution &&
        (() => {
          const runNode = (runExecution.nodes ?? []).find((n) => n.node_id === node.id)
          const isPinned = pinnedOutputs ? node.id in pinnedOutputs : false
          return (
            <div className="rounded-lg border border-surface-700/50 bg-surface-800/50 px-3 py-2 space-y-2" data-testid="inspector-run">
              <p className="text-xs font-medium text-surface-300">
                Last run {runExecution.is_test ? '(test)' : ''}
              </p>
              {runNode ? (
                <>
                  <p className="text-xs text-surface-400">
                    Status:{' '}
                    <span
                      className={
                        runNode.status === 'failed'
                          ? 'text-red-400'
                          : runNode.status === 'completed'
                            ? 'text-emerald-400'
                            : 'text-surface-300'
                      }
                    >
                      {runNode.status}
                    </span>
                    {(runNode.prompt_tokens != null || runNode.completion_tokens != null) &&
                      ` · ${(runNode.prompt_tokens ?? 0) + (runNode.completion_tokens ?? 0)} tokens`}
                    {runNode.cost_usd != null && ` · $${Number(runNode.cost_usd).toFixed(4)}`}
                  </p>
                  {runNode.status === 'failed' && runNode.error_message && (
                    <p className="text-xs text-red-400">{runNode.error_message}</p>
                  )}
                  {isPinned && (
                    <p className="text-xs text-violet-300" data-testid="inspector-pinned-banner">
                      Output pinned — future test runs reuse it instead of running this node.
                    </p>
                  )}
                  <div className="flex flex-wrap gap-2">
                    {onRerunNode && (
                      <RerunNodeBox
                        key={node.id}
                        nodeId={node.id}
                        rerunning={rerunningNodeId === node.id}
                        onRerunNode={onRerunNode}
                      />
                    )}
                    {runNode.status === 'completed' && runNode.output_data != null && onPinNode && onUnpinNode && (
                      <button
                        type="button"
                        onClick={() =>
                          isPinned ? onUnpinNode(node.id) : onPinNode(node.id, runNode.output_data)
                        }
                        className="btn-secondary text-xs py-1.5 px-3"
                        data-testid="inspector-pin-node"
                      >
                        {isPinned ? 'Unpin output' : 'Pin output'}
                      </button>
                    )}
                  </div>
                </>
              ) : (
                <p className="text-xs text-surface-500">This node did not run in that execution.</p>
              )}
            </div>
          )
        })()}
    </div>
  )
}
