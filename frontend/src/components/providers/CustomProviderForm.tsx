import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { AlertTriangleIcon, CheckIcon, KeyIcon, RefreshCwIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'

/** Add ANY provider: name + OpenAI-compatible base URL + key + default model.

 * One generic code path covers OpenRouter, Groq-likes, Ollama, vLLM, any
 * gateway. The key is stored encrypted server-side and never comes back:
 * the list shows only a masked hint. Fetch models lists the endpoint's
 * models before saving, so a typo in the URL fails here, not at first chat.
 * Keys live in React state only, never in localStorage.
 */
export default function CustomProviderForm({ embedded = false }: { embedded?: boolean }) {
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [model, setModel] = useState('')
  const [models, setModels] = useState<string[]>([])
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [testMsg, setTestMsg] = useState<{ ok: boolean; text: string } | null>(null)

  const missing: string[] = []
  if (!name.trim()) missing.push('name')
  if (!baseUrl.trim()) missing.push('base URL')
  if (!apiKey.trim()) missing.push('API key')
  if (!model.trim()) missing.push('default model')
  const canSave = missing.length === 0

  const fetchModels = useMutation({
    mutationFn: () =>
      api.post<{ models: string[] }>('/mcp/providers/custom/fetch-models', {
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
      }).then((r) => r.data),
    onSuccess: (data) => {
      setModels(data.models || [])
      setError('')
      if (!data.models?.length) {
        setError('Connected, but the endpoint listed no models. Check the base URL.')
      } else if (!model.trim()) {
        setModel(data.models[0])
      }
      toast.success(`Found ${data.models?.length || 0} models`)
    },
    onError: (err: unknown) => {
      setError(apiErrorMessage(err, 'Could not list models'))
      setModels([])
    },
  })

  const saveMutation = useMutation({
    mutationFn: () =>
      api.put('/mcp/providers/custom', {
        provider: 'custom',
        api_key: apiKey.trim(),
        base_url: baseUrl.trim(),
        default_model: model.trim(),
        display_name: name.trim(),
      }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.providerConfigs })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setSaved(true)
      setError('')
      setTestMsg(null)
      toast.success(`Custom provider "${name.trim()}" saved`)
      // Auto-test in background, same as the built-in add flow.
      api.post<{ success: boolean; message: string }>('/mcp/providers/custom/test')
        .then((r) => setTestMsg({ ok: r.data.success, text: r.data.message }))
        .catch((err: unknown) => setTestMsg({ ok: false, text: apiErrorMessage(err, 'Connection test failed') }))
      setApiKey('')
    },
    onError: (err: unknown) => setError(apiErrorMessage(err, 'Failed to save custom provider')),
  })

  const handleSave = () => {
    if (!canSave) {
      setError(`Missing ${missing.join(', ')}. All four fields are required for a custom provider.`)
      return
    }
    setSaved(false)
    setTestMsg(null)
    saveMutation.mutate()
  }

  return (
    <div className={embedded ? '' : 'glass-panel p-5'}>
      {embedded ? (
        <p className="text-xs text-surface-500 mb-1">Any OpenAI-compatible endpoint: your own gateway, Ollama, vLLM, OpenRouter, anything with a /v1 API.</p>
      ) : (
        <div className="flex items-center gap-3 mb-1">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-surface-500 to-surface-700 flex items-center justify-center shadow-lg flex-shrink-0">
            <KeyIcon size={18} className="text-white" />
          </div>
          <div className="min-w-0">
            <h2 className="font-semibold text-sm">Add a custom provider</h2>
            <p className="text-xs text-surface-500">Any OpenAI-compatible endpoint: your own gateway, Ollama, vLLM, OpenRouter, anything with a /v1 API.</p>
          </div>
        </div>
      )}

      <div className="grid gap-3 sm:grid-cols-2 mt-4">
        <div className="min-w-0">
          <label className="block text-xs text-surface-500 mb-1" htmlFor="custom-name">Name *</label>
          <input
            id="custom-name"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="My vLLM box"
            className="input-field w-full"
            autoComplete="off"
          />
        </div>
        <div className="min-w-0">
          <label className="block text-xs text-surface-500 mb-1" htmlFor="custom-model">Default model *</label>
          {models.length > 0 ? (
            <select
              id="custom-model"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              className="input-field w-full"
            >
              {models.map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </select>
          ) : (
            <input
              id="custom-model"
              type="text"
              value={model}
              onChange={(e) => setModel(e.target.value)}
              placeholder="e.g. my-model"
              className="input-field w-full font-mono text-sm"
              autoComplete="off"
            />
          )}
        </div>
      </div>

      <div className="grid gap-3 mt-3">
        <div className="min-w-0">
          <label className="block text-xs text-surface-500 mb-1" htmlFor="custom-url">Base URL *</label>
          <input
            id="custom-url"
            type="url"
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://my-gateway.example.com/v1"
            className="input-field w-full font-mono text-sm"
            autoComplete="off"
            spellCheck={false}
          />
        </div>
        <div className="min-w-0">
          <label className="block text-xs text-surface-500 mb-1" htmlFor="custom-key">API key *</label>
          <input
            id="custom-key"
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder="Paste the key (stored encrypted, never shown again)"
            className="input-field w-full font-mono text-sm"
            autoComplete="off"
            spellCheck={false}
          />
        </div>
      </div>

      <div className="flex flex-col sm:flex-row gap-2 mt-4">
        <button
          onClick={() => fetchModels.mutate()}
          disabled={!baseUrl.trim() || !apiKey.trim() || fetchModels.isPending}
          className="btn-secondary flex items-center justify-center gap-2 text-sm w-full sm:w-auto"
        >
          {fetchModels.isPending ? (
            <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
          ) : (
            <RefreshCwIcon size={14} />
          )}
          {fetchModels.isPending ? 'Fetching…' : 'Fetch models'}
        </button>
        <button
          onClick={handleSave}
          disabled={saveMutation.isPending}
          className="btn-primary flex items-center justify-center gap-2 text-sm w-full sm:w-auto sm:flex-1"
        >
          {saveMutation.isPending ? (
            <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
          ) : (
            <CheckIcon size={14} />
          )}
          {saveMutation.isPending ? 'Saving…' : 'Save custom provider'}
        </button>
      </div>

      {models.length > 0 && (
        <p className="mt-3 text-xs text-surface-500">
          {models.length} model{models.length !== 1 ? 's' : ''} found at this endpoint. Pick one as the default above.
        </p>
      )}

      {error && (
        <div className="mt-3 flex items-start gap-2 px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-sm text-red-400">
          <AlertTriangleIcon size={16} className="flex-shrink-0 mt-0.5" />
          <span className="min-w-0 break-words">{error}</span>
        </div>
      )}

      {saved && (
        <div className={cn('mt-3 flex items-start gap-2 px-4 py-3 rounded-xl text-sm border', testMsg && !testMsg.ok ? 'bg-red-500/10 border-red-500/20 text-red-400' : 'bg-emerald-500/10 border-emerald-500/20 text-emerald-400')}>
          <CheckIcon size={16} className="flex-shrink-0 mt-0.5" />
          <span className="min-w-0 break-words">
            Custom provider saved.
            {testMsg ? ` Connection test: ${testMsg.text}` : ' Testing connection…'}
          </span>
        </div>
      )}
    </div>
  )
}
