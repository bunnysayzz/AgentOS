import { useEffect, useRef, useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import api from '@/services/api'
import { KeyIcon, AlertTriangleIcon } from '@/components/Icons'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import { SkeletonCard } from '@/components/Skeleton'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import ProviderCard from '@/components/providers/ProviderCard'
import AddProviderForm from '@/components/providers/AddProviderForm'
import WorkspaceOverrides from '@/components/providers/WorkspaceOverrides'
import ModelCatalog from '@/components/mcp/ModelCatalog'
import { confirm } from '@/stores/confirmStore'
import {
  getProviderColor, getProviderLabel,
  type AddStatus, type DetectResult, type ProviderConfig,
  type ProviderPreset, type ProviderSaveData, type TestResult,
} from '@/components/providers/types'
import { keys } from '@/api/keys'

export default function Providers() {
  const qc = useQueryClient()
  const [apiKeyInput, setApiKeyInput] = useState('')
  const keyInputRef = useRef<HTMLInputElement>(null)
  const modelsRef = useRef<HTMLDivElement>(null)
  const [searchParams, setSearchParams] = useSearchParams()

  // ?section=models (old /mcp?tab=models deep link) scrolls to the
  // model catalog: models belong with providers.
  useEffect(() => {
    if (searchParams.get('section') === 'models') {
      modelsRef.current?.scrollIntoView({ behavior: 'smooth' })
    }
  }, [searchParams])

  // ?new=1 (dashboard CTA) lands on the add-provider form: focus the key input.
  useEffect(() => {
    if (searchParams.get('new') === '1') {
      keyInputRef.current?.focus()
      const next = new URLSearchParams(searchParams)
      next.delete('new')
      setSearchParams(next, { replace: true })
    }
    // Entry point only - run once on mount.
  }, [])
  const [preset, setPreset] = useState<ProviderPreset | null>(null)
  const [customMode, setCustomMode] = useState(false)
  const [addStatus, setAddStatus] = useState<AddStatus>('idle')
  const [addResult, setAddResult] = useState<{ label: string; provider: string; color: string } | null>(null)
  const [addError, setAddError] = useState('')
  const [editProvider, setEditProvider] = useState<string | null>(null)
  const [showPassword, setShowPassword] = useState<Record<string, boolean>>({})
  const [testResults, setTestResults] = useState<Record<string, TestResult>>({})

  const { data: configs, isLoading, isError, error, refetch } = useQuery({
    queryKey: keys.providerConfigs,
    queryFn: () => api.get<ProviderConfig[]>('/mcp/providers').then((r) => r.data),
  })

  const configList: ProviderConfig[] = Array.isArray(configs) ? configs : []

  // ── Mutations ──
  const deleteMutation = useMutation({
    mutationFn: (provider: string) => api.delete(`/mcp/providers/${provider}`),
    onSuccess: (_, provider) => {
      qc.invalidateQueries({ queryKey: keys.providerConfigs })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      toast.success(`Removed ${getProviderLabel(provider)}`)
      setEditProvider(null)
    },
    onError: (err: unknown, _provider: string) => {
      toast.error('Failed to remove', apiErrorMessage(err))
    },
  })

  const testMutation = useMutation({
    mutationFn: (provider: string) =>
      api.post<TestResult>(`/mcp/providers/${provider}/test`).then((r) => r.data),
    onSuccess: (data) => {
      setTestResults((prev) => ({ ...prev, [data.provider]: data }))
      if (data.success) toast.success(`${getProviderLabel(data.provider)}: Connected!`)
      else toast.error(`${getProviderLabel(data.provider)}: ${data.message}`)
    },
    onError: (err: unknown, provider: string) => {
      const msg = apiErrorMessage(err, 'Connection failed')
      setTestResults((prev) => ({ ...prev, [provider]: { provider, success: false, message: msg } }))
    },
  })

  const saveMutation = useMutation({
    mutationFn: ({ provider, data }: { provider: string; data: ProviderSaveData }) =>
      api.put(`/mcp/providers/${provider}`, data).then((r) => r.data),
    onSuccess: (_, vars) => {
      qc.invalidateQueries({ queryKey: keys.providerConfigs })
      toast.success(`${getProviderLabel(vars.provider)} updated!`)
      setEditProvider(null)
    },
    onError: (err: unknown, _vars) => {
      toast.error('Failed to update', apiErrorMessage(err))
    },
  })

  // ── Add / Detect + Save in one click ──
  const handleAdd = async () => {
    const key = apiKeyInput.trim()
    if (!key || key.length < 3) {
      toast.error('Invalid key', 'Please paste a valid API key')
      return
    }

    setAddStatus('detecting')
    setAddResult(null)
    setAddError('')

    try {
      let detected: DetectResult

      if (preset) {
        // One-click preset: provider known, skip key detection.
        detected = {
          detected: true,
          provider: preset.provider,
          label: preset.label,
          base_url: null,
          default_model: preset.default_model,
        }
      } else {
        // Step 1: Detect provider from the key format. POST, not GET:
        // the key rides in the body, never in a URL (logs/history).
        const detectRes = await api.post<DetectResult>('/mcp/providers/detect', { api_key: key })
        detected = detectRes.data

        if (!detected.detected) {
          setAddStatus('error')
          setAddError('Could not identify this key. Pick a provider below (e.g. Mistral, whose keys have no prefix to detect) and try again.')
          return
        }
      }

      // Step 2: Save provider (base_url null → backend default for the provider)
      setAddStatus('saving')
      await api.put(`/mcp/providers/${detected.provider}`, {
        provider: detected.provider,
        api_key: key,
        base_url: detected.base_url || null,
        default_model: detected.default_model || null,
      })

      // Success!
      qc.invalidateQueries({ queryKey: keys.providerConfigs })
      qc.invalidateQueries({ queryKey: keys.dashboardStats() })
      setAddStatus('done')
      setAddResult({
        label: detected.label,
        provider: detected.provider as string,
        color: getProviderColor(detected.provider as string),
      })
      toast.success(`${detected.label} configured!`)

      // Auto-test in background
      setTimeout(() => testMutation.mutate(detected.provider as string), 500)

      // Reset after 3s
      setTimeout(() => {
        setAddStatus('idle')
        setAddResult(null)
        setPreset(null)
        setApiKeyInput('')
      }, 3000)

    } catch (err: unknown) {
      setAddStatus('error')
      setAddError(apiErrorMessage(err, 'Connection error'))
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="LLM Providers"
        subtitle="Add API keys for AI providers. We auto-detect the provider & model."
      />

      <p className="text-xs text-surface-500 -mt-3">
        Not sure which key goes where? <Link to="/keys" className="text-primary-400 hover:text-primary-300">Keys &amp; Secrets</Link> explains all four kinds.
      </p>

      <AddProviderForm
        apiKeyInput={apiKeyInput}
        onApiKeyChange={(value) => {
          setApiKeyInput(value)
          if (addStatus !== 'idle') { setAddStatus('idle'); setAddResult(null); setAddError('') }
        }}
        keyInputRef={keyInputRef}
        preset={preset}
        onPresetToggle={(p) => {
          setPreset(preset?.provider === p.provider ? null : p)
          setCustomMode(false)
          setAddStatus('idle')
          setAddResult(null)
          setAddError('')
        }}
        customMode={customMode}
        onCustomToggle={() => {
          setCustomMode(!customMode)
          setPreset(null)
          setAddStatus('idle')
          setAddResult(null)
          setAddError('')
        }}
        addStatus={addStatus}
        addResult={addResult}
        addError={addError}
        onAdd={() => { void handleAdd() }}
      />

      {/* ── Configured Providers ── */}
      {isLoading ? (
        <div className="grid gap-3">
          {[1, 2, 3].map((i) => <SkeletonCard key={i} />)}
        </div>
      ) : configList.length > 0 ? (
        <div className="grid gap-3">
          {configList.map((config) => (
            <ProviderCard
              key={config.provider}
              config={config}
              label={config.display_name || getProviderLabel(config.provider)}
              color={getProviderColor(config.provider)}
              testResult={testResults[config.provider]}
              editOpen={editProvider === config.provider}
              showPassword={!!showPassword[config.provider]}
              savePending={saveMutation.isPending}
              testPending={testMutation.isPending}
              onTest={(provider) => testMutation.mutate(provider)}
              onDelete={(provider) => confirm.danger('Remove API key?', `Remove the ${getProviderLabel(provider)} API key? Agents using this provider will stop working until a key is added again.`, async () => deleteMutation.mutate(provider))}
              onToggleEdit={(provider) => setEditProvider(editProvider === provider ? null : provider)}
              onTogglePassword={(provider) => setShowPassword((p) => ({ ...p, [provider]: !p[provider] }))}
              onSave={(provider, apiKey) => {
                saveMutation.mutate({
                  provider,
                  data: { provider, api_key: apiKey, base_url: config.base_url, default_model: config.default_model },
                })
              }}
            />
          ))}
        </div>
      ) : isError ? (
        // A failed list is not an empty list: the old code fell through
        // to "No providers configured" and the skeleton-looking page
        // never said anything was wrong. Show the failure and a retry.
        <div className="glass-panel p-5 space-y-3">
          <div className="flex items-start gap-2 text-sm text-red-400">
            <AlertTriangleIcon size={16} className="flex-shrink-0 mt-0.5" />
            <span>Could not load providers: {apiErrorMessage(error, 'the provider list failed to load')}</span>
          </div>
          <button onClick={() => refetch()} className="btn-secondary text-sm">
            Retry
          </button>
        </div>
      ) : (
        <EmptyState
          icon={<KeyIcon size={24} />}
          title="No providers configured"
          description="Paste an API key above and click &quot;Add Provider&quot;. We support 30+ providers."
        />
      )}
      {/* ── Workspace overrides ── */}
      <WorkspaceOverrides />

      {/* ── Models ── */}
      <div ref={modelsRef} className="space-y-3">
        <div className="flex items-center gap-2">
          <h2 className="microlabel">Models</h2>
          <span className="h-px flex-1 bg-white/[0.06]" />
        </div>
        <p className="text-xs text-surface-500">
          The model catalog the gateway routes to, priced per model. Models live here with providers, not on the MCP page.
        </p>
        <ModelCatalog />
      </div>
    </div>
  )
}
