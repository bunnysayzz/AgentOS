import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { getProviderLabel, PROVIDER_PRESETS } from '@/components/providers/types'
import { confirm } from '@/stores/confirmStore'
import { keys } from '@/api/keys'

interface WorkspaceOverride {
  workspace_id: string
  provider: string
  base_url: string | null
  default_model: string | null
  display_name: string | null
  key_hint: string | null
  is_active: boolean
  last_tested_at: string | null
  last_error: string | null
}

interface WorkspaceSummary {
  id: string
  name: string
}

/** Workspace-scoped provider overrides: a workspace brings its own key.

 * The override wins over the instance default for that workspace only.
 * Keys are stored encrypted server-side and never come back in a GET,
 * so the form only ever sends a key, it never displays one.
 */
export default function WorkspaceOverrides() {
  const qc = useQueryClient()
  const [wsId, setWsId] = useState<string>('')
  const [provider, setProvider] = useState('openai')
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [model, setModel] = useState('')
  const [displayName, setDisplayName] = useState('')
  const isCustom = provider === 'custom'
  const [testResult, setTestResult] = useState<{ provider: string; success: boolean; message: string } | null>(null)

  const { data: workspaces } = useQuery({
    queryKey: keys.workspaces,
    queryFn: () => api.get<WorkspaceSummary[]>('/workspaces/').then((r) => r.data),
  })
  const wsList: WorkspaceSummary[] = Array.isArray(workspaces) ? workspaces : []
  const selectedWs = wsId || wsList[0]?.id || ''

  const { data: overrides, isLoading } = useQuery({
    queryKey: keys.workspaceProviders(selectedWs),
    queryFn: () => api.get<WorkspaceOverride[]>(`/workspaces/${selectedWs}/providers`).then((r) => r.data),
    enabled: !!selectedWs,
  })
  const overrideList: WorkspaceOverride[] = Array.isArray(overrides) ? overrides : []

  const saveMutation = useMutation({
    mutationFn: () =>
      api.put(`/workspaces/${selectedWs}/providers/${provider}`, {
        provider,
        api_key: apiKey.trim(),
        base_url: baseUrl.trim() || null,
        default_model: model.trim() || null,
        display_name: displayName.trim() || null,
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.workspaceProviders(selectedWs) })
      toast.success(`${isCustom ? displayName.trim() || 'Custom' : getProviderLabel(provider)} override saved for this workspace`)
      setApiKey('')
    },
    onError: (err: unknown) => toast.error('Failed to save override', apiErrorMessage(err)),
  })

  const deleteMutation = useMutation({
    mutationFn: (prov: string) => api.delete(`/workspaces/${selectedWs}/providers/${prov}`),
    onSuccess: (_, prov) => {
      qc.invalidateQueries({ queryKey: keys.workspaceProviders(selectedWs) })
      toast.success(`${getProviderLabel(prov)} override removed, instance default applies again`)
    },
    onError: (err: unknown) => toast.error('Failed to remove override', apiErrorMessage(err)),
  })

  const testMutation = useMutation({
    mutationFn: (prov: string) =>
      api.post<{ provider: string; success: boolean; message: string }>(`/workspaces/${selectedWs}/providers/${prov}/test`).then((r) => r.data),
    onSuccess: (data) => {
      setTestResult(data)
      if (data.success) toast.success(`${getProviderLabel(data.provider)} override: Connected!`)
      else toast.error(`${getProviderLabel(data.provider)} override: ${data.message}`)
    },
    onError: (err: unknown) => toast.error('Connection test failed', apiErrorMessage(err)),
  })

  return (
    <div className="space-y-3">
      <div>
        <h2 className="font-semibold">Workspace overrides</h2>
        <p className="text-xs text-surface-500 mt-0.5">
          Give one workspace its own provider key. The override wins over the instance default
          for that workspace only, and is stored encrypted. Pick a workspace, then save a key.
        </p>
      </div>

      {wsList.length === 0 ? (
        <p className="text-sm text-surface-500">Create a workspace first to set a provider override.</p>
      ) : (
        <>
          <div>
            <label className="block text-sm font-medium text-surface-300 mb-1.5">Workspace</label>
            <select
              value={selectedWs}
              onChange={(e) => { setWsId(e.target.value); setTestResult(null) }}
              className="input-field"
            >
              {wsList.map((w) => (
                <option key={w.id} value={w.id}>{w.name}</option>
              ))}
            </select>
          </div>

          {isLoading ? (
            <p className="text-sm text-surface-500">Loading overrides…</p>
          ) : overrideList.length > 0 ? (
            <div className="grid gap-2">
              {overrideList.map((o) => (
                <div key={o.provider} className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-3 rounded-xl bg-surface-800/50 border border-surface-700/50">
                  <div className="min-w-0">
                    <p className="font-medium text-sm">{o.display_name || getProviderLabel(o.provider)}</p>
                    <p className="text-xs text-surface-500 truncate">
                      {o.default_model || 'default model'} {o.base_url ? `· ${o.base_url}` : ''}
                      {o.key_hint ? ` · key ${o.key_hint}` : ''}
                      {o.last_error ? ` · last test failed: ${o.last_error}` : ''}
                      {testResult?.provider === o.provider ? ` · ${testResult.success ? 'Connected!' : testResult.message}` : ''}
                    </p>
                  </div>
                  <div className="flex gap-2 flex-shrink-0">
                    <button onClick={() => testMutation.mutate(o.provider)} disabled={testMutation.isPending} className="btn-secondary text-xs">Test</button>
                    <button
                      onClick={() => confirm.danger('Remove override?', `Remove the ${o.display_name || getProviderLabel(o.provider)} override for this workspace? The workspace will use the instance default again.`, async () => deleteMutation.mutate(o.provider))}
                      className="btn-secondary text-xs"
                    >
                      Remove
                    </button>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <p className="text-sm text-surface-500">No overrides for this workspace yet. It uses the instance defaults above.</p>
          )}

          <div className="p-3 rounded-xl bg-surface-800/50 border border-surface-700/50 space-y-2">
            <p className="text-sm font-medium">Add or replace an override</p>
            <div className="grid gap-2 sm:grid-cols-2">
              <div>
                <label className="block text-xs text-surface-500 mb-1">Provider</label>
                <select value={provider} onChange={(e) => setProvider(e.target.value)} className="input-field">
                  {PROVIDER_PRESETS.map((p) => (
                    <option key={p.provider} value={p.provider}>{p.label}</option>
                  ))}
                  <option value="agentrouter">AgentRouter (DeepSeek V4)</option>
                  <option value="cerebras">Cerebras</option>
                  <option value="llmapi">LLM API</option>
                  <option value="custom">Custom provider…</option>
                </select>
              </div>
              <div>
                <label className="block text-xs text-surface-500 mb-1">Default model{isCustom ? ' *' : ' (optional)'}</label>
                <input
                  type="text"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  placeholder="e.g. gpt-4o-mini"
                  className="input-field"
                />
              </div>
            </div>
            {isCustom && (
              <div>
                <label className="block text-xs text-surface-500 mb-1">Name *</label>
                <input
                  type="text"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="e.g. My vLLM box"
                  className="input-field"
                />
              </div>
            )}
            <div>
              <label className="block text-xs text-surface-500 mb-1">API key</label>
              <input
                type="password"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                placeholder="Paste the workspace key (never shown again)"
                className="input-field"
                autoComplete="off"
              />
            </div>
            <div>
              <label className="block text-xs text-surface-500 mb-1">Base URL{isCustom ? ' *' : ' (optional)'}</label>
              <input
                type="text"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder={isCustom ? 'https://my-gateway.example.com/v1' : 'Leave blank for the provider default'}
                className="input-field"
              />
            </div>
            {isCustom && (
              <p className="text-xs text-surface-500">
                A custom override needs a name, a base URL and a default model. The server checks
                all three when you save and says which one is missing.
              </p>
            )}
            <button
              onClick={() => saveMutation.mutate()}
              disabled={!apiKey.trim() || (isCustom && (!displayName.trim() || !baseUrl.trim() || !model.trim())) || saveMutation.isPending}
              className="btn-primary text-sm w-full sm:w-auto"
            >
              {saveMutation.isPending ? 'Saving…' : 'Save override'}
            </button>
          </div>
        </>
      )}
    </div>
  )
}
