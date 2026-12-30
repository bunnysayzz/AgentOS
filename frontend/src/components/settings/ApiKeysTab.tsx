import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { fetchApiKeys } from '@/services/graphql'
import { apiErrorDetail } from '@/types/api'
import { toast } from '@/stores/toastStore'
import { confirm } from '@/stores/confirmStore'
import { SkeletonTable } from '@/components/Skeleton'
import EmptyState from '@/components/EmptyState'
import McpServerSection from '@/components/mcp/McpServerSection'
import { KeyIcon, PlusIcon, CopyIcon, EyeIcon, EyeOffIcon, CheckCircleIcon } from '@/components/Icons'
import { cn } from '@/utils/cn'
import { keys as queryKeys } from '@/api/keys'

interface ApiKey {
  id: string
  name: string
  key_prefix: string
  is_active: boolean
  scopes: string | null
  last_used_at: string | null
  expires_at: string | null
  created_at: string
  grace_expires_at?: string | null
  rotated_from?: string | null
  rotated_to?: string | null
}

interface ApiKeyCreated extends ApiKey {
  full_key: string
}

// The same three scopes the backend enforces, in plain language.
// Read lets a key look at things, Write lets it create and run things,
// Admin covers workspace members, budgets, and other keys. Admin
// implies Write, Write implies Read, exactly as the backend checks.
// New keys default to Read + Write only: least privilege, Admin is
// opt-in because it can mint and revoke other keys.
const SCOPE_OPTIONS: Array<{ value: string; label: string; hint: string }> = [
  { value: 'read', label: 'Read', hint: 'View workspaces, agents, runs, and costs' },
  { value: 'write', label: 'Write', hint: 'Create and run things, including agent runs and chats' },
  { value: 'admin', label: 'Admin', hint: 'Manage members, budgets, and other API keys' },
]

const DEFAULT_SCOPES = ['read', 'write']

// Expiry presets, in days. The backend stores expires_at and rejects
// expired keys, so this is a real cutoff, not a label. 90 days by
// default so a forgotten key does not live forever; Never stays an
// explicit choice for long-lived automation.
const EXPIRY_OPTIONS: Array<{ value: string; label: string; days: number | null }> = [
  { value: '30', label: '30 days', days: 30 },
  { value: '90', label: '90 days', days: 90 },
  { value: '365', label: '1 year', days: 365 },
  { value: 'never', label: 'Never expires', days: null },
]

const SCOPE_LABELS: Record<string, string> = {
  read: 'Read',
  write: 'Write',
  admin: 'Admin',
}

function scopeNames(scopes: string | null): string {
  if (scopes === null || scopes === undefined) return 'Full access'
  const parts = scopes.split(',').map((s) => s.trim()).filter(Boolean)
  if (parts.length === 0) return 'No scopes'
  return parts.map((s) => SCOPE_LABELS[s] ?? s).join(', ')
}

function formatDate(value: string | null): string {
  if (!value) return 'Never'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? 'Never' : date.toLocaleDateString()
}

function isExpired(key: ApiKey): boolean {
  return !!key.expires_at && new Date(key.expires_at).getTime() < Date.now()
}

// A rotated-away key keeps working until its grace expiry, then
// stops even though it still reads active. Say which side of that
// line it is on, with the date. Revoked wins over grace (#522):
// revoke only flips is_active and leaves grace_expires_at on the
// row, and the backend rejects an inactive key before it ever
// looks at grace, so a revoked key is not in grace at all.
function graceChip(key: ApiKey): string | null {
  if (!key.is_active || !key.grace_expires_at) return null
  const until = new Date(key.grace_expires_at).getTime()
  if (Number.isNaN(until)) return null
  return until > Date.now()
    ? `Grace until ${formatDate(key.grace_expires_at)}`
    : `Grace ended ${formatDate(key.grace_expires_at)}`
}

export default function ApiKeysTab() {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [keyName, setKeyName] = useState('')
  const [selectedScopes, setSelectedScopes] = useState<string[]>(DEFAULT_SCOPES)
  const [expiry, setExpiry] = useState('90')
  const [createdKey, setCreatedKey] = useState<ApiKeyCreated | null>(null)
  const [copied, setCopied] = useState(false)
  const [showKey, setShowKey] = useState(false)

  const { data: keys, isLoading } = useQuery({
    queryKey: queryKeys.apiKeys,
    queryFn: () => fetchApiKeys(),
  })

  const createMutation = useMutation({
    mutationFn: (input: { name: string; scopes: string[]; expires_at: string | null }) =>
      api.post<ApiKeyCreated>('/api-keys/', input),
    onSuccess: (res) => {
      setCreatedKey(res.data)
      setShowKey(false)
      // Put the new key in the list cache right away. Invalidating
      // alone left the old (often empty) list under the show-once
      // panel until the refetch landed, so it read "No active keys"
      // under the key just created. The full key never goes in the
      // list cache, only the row fields.
      const row = { ...res.data } as ApiKey & { full_key?: string }
      delete row.full_key
      qc.setQueryData<ApiKey[]>(queryKeys.apiKeys, (prev) => {
        const list = Array.isArray(prev) ? prev : []
        return [row, ...list.filter((k) => k.id !== row.id)]
      })
      toast.success('API key created', 'Copy your key now. It won\'t be shown again.')
      qc.invalidateQueries({ queryKey: queryKeys.apiKeys })
      qc.invalidateQueries({ queryKey: queryKeys.dashboardStats() })
      setKeyName('')
      setSelectedScopes(DEFAULT_SCOPES)
      setExpiry('90')
      setShowCreate(false)
    },
    onError: (err: unknown) => {
      toast.error('Failed to create key', apiErrorDetail(err))
    },
  })

  const toggleScope = (value: string) => {
    setSelectedScopes((prev) =>
      prev.includes(value) ? prev.filter((s) => s !== value) : [...prev, value],
    )
  }

  const submitCreate = () => {
    const option = EXPIRY_OPTIONS.find((o) => o.value === expiry)
    const expiresAt = option?.days
      ? new Date(Date.now() + option.days * 24 * 60 * 60 * 1000).toISOString()
      : null
    createMutation.mutate({ name: keyName.trim(), scopes: selectedScopes, expires_at: expiresAt })
  }

  const revokeMutation = useMutation({
    mutationFn: (id: string) => api.delete(`/api-keys/${id}`),
    onSuccess: (_res, id) => {
      // Mark the cached row revoked right away, like create inserts
      // its row: invalidating alone left the key reading Active
      // under the success toast until the refetch landed (#462).
      qc.setQueryData<ApiKey[]>(queryKeys.apiKeys, (prev) =>
        Array.isArray(prev)
          ? prev.map((k) => (k.id === id ? { ...k, is_active: false } : k))
          : prev,
      )
      // The show-once box must not outlive its key (#522): revoking
      // the revealed key, created or rotated in, clears the reveal
      // instead of leaving a dead secret on screen to copy.
      setCreatedKey((prev) => (prev?.id === id ? null : prev))
      setShowKey(false)
      setCopied(false)
      toast.success('API key revoked', 'The key has been deactivated.')
      qc.invalidateQueries({ queryKey: queryKeys.apiKeys })
      qc.invalidateQueries({ queryKey: queryKeys.dashboardStats() })
    },
    onError: (err: unknown) => {
      toast.error('Failed to revoke key', apiErrorDetail(err))
    },
  })

  const rotateMutation = useMutation({
    mutationFn: (id: string) => api.post(`/api-keys/${id}/rotate`, { grace_hours: 24 }),
    onSuccess: (res) => {
      setCreatedKey(res.data as ApiKeyCreated)
      // A rotated-in key starts hidden like a created one, even if
      // the previous reveal was left showing.
      setShowKey(false)
      setCopied(false)
      // Same cache insert as create, so the new key has its row
      // (and its Revoke button) before the refetch lands. The full
      // key never goes in the list cache.
      const row = { ...(res.data as ApiKeyCreated) } as ApiKey & { full_key?: string }
      delete row.full_key
      if (row.id) {
        qc.setQueryData<ApiKey[]>(queryKeys.apiKeys, (prev) => {
          const list = Array.isArray(prev) ? prev : []
          return [row, ...list.filter((k) => k.id !== row.id)]
        })
      }
      toast.success('Key rotated', 'New key shown once. The old key works for 24 more hours, then stops.')
      qc.invalidateQueries({ queryKey: queryKeys.apiKeys })
    },
    onError: (err: unknown) => toast.error('Failed to rotate key', apiErrorDetail(err)),
  })

  const handleRevoke = (key: ApiKey) => {
    confirm.danger(
      'Revoke API Key?',
      `This will permanently deactivate "${key.name}" (${key.key_prefix}...). Any services using this key will lose access.`,
      async () => { await revokeMutation.mutateAsync(key.id) },
    )
  }

  const handleCopy = (fullKey: string) => {
    navigator.clipboard.writeText(fullKey)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }

  const keyList: ApiKey[] = Array.isArray(keys) ? keys : []
  const activeKeys = keyList.filter((k) => k.is_active)
  const revokedKeys = keyList.filter((k) => !k.is_active)

  const renderKeyRow = (key: ApiKey) => (
    <div
      key={key.id}
      className={cn(
        'flex flex-col gap-3 px-5 py-4 border-b border-surface-700/30 last:border-0 sm:flex-row sm:items-center sm:justify-between',
        !key.is_active && 'opacity-60',
      )}
    >
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium text-surface-200 min-w-0 break-words">{key.name}</span>
          {!key.is_active && (
            <span className="chip text-xs !border-red-500/30 !text-red-400 !bg-red-500/10">
              Revoked
            </span>
          )}
          {key.is_active && isExpired(key) && (
            <span className="chip text-xs !border-amber-500/30 !text-amber-400 !bg-amber-500/10">
              Expired
            </span>
          )}
          {graceChip(key) && (
            <span className="chip text-xs !border-amber-500/30 !text-amber-400 !bg-amber-500/10">
              {graceChip(key)}
            </span>
          )}
        </div>
        <code className="mt-1 block text-xs text-surface-500 font-mono break-all">
          {key.key_prefix}••••••••
        </code>
        <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-surface-500">
          <span>Scopes: {scopeNames(key.scopes)}</span>
          <span>Created {formatDate(key.created_at)}</span>
          <span>Last used {formatDate(key.last_used_at)}</span>
          <span>
            {key.expires_at
              ? `${isExpired(key) ? 'Expired' : 'Expires'} ${formatDate(key.expires_at)}`
              : 'Never expires'}
          </span>
        </dl>
      </div>
      {key.is_active && (
        <div className="flex gap-2 flex-shrink-0 self-start sm:self-center">
        <button
          onClick={() => rotateMutation.mutate(key.id)}
          disabled={rotateMutation.isPending}
          className="rounded-lg border border-surface-600/30 px-3 py-1.5 text-xs text-surface-400 transition-all hover:border-primary-500/40 hover:text-primary-300 disabled:opacity-50"
        >
          Rotate
        </button>
        <button
          onClick={() => handleRevoke(key)}
          className="flex-shrink-0 self-start rounded-lg border border-surface-600/30 px-3 py-1.5 text-xs text-surface-400 transition-all hover:border-red-500/40 hover:bg-red-500/10 hover:text-red-400 sm:self-center"
        >
          Revoke
        </button>
        </div>
      )}
    </div>
  )

  return (
    <div className="space-y-6">
      {/* Keys first, like every platform people already know: the list
          is the page, connect instructions come after it. */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-surface-200">Your API keys</h3>
          <p className="mt-1 text-sm text-surface-400">
            Manage API keys for programmatic access. A key is shown once when you create
            it, then only its prefix stays visible here.
          </p>
        </div>
        <button
          onClick={() => { setShowCreate(true); setCreatedKey(null) }}
          className="btn-primary flex items-center gap-2 flex-shrink-0"
        >
          <PlusIcon size={16} />
          Create key
        </button>
      </div>

      {/* Create form */}
      {showCreate && !createdKey && (
        <div className="glass-panel p-5 space-y-4">
          <h3 className="text-sm font-semibold text-surface-200">New API Key</h3>
          <div>
            <label htmlFor="api-key-name" className="text-xs font-medium text-surface-300">
              Name
            </label>
            <input
              id="api-key-name"
              type="text"
              value={keyName}
              onChange={(e) => setKeyName(e.target.value)}
              placeholder="e.g., Production CI"
              className="input-field mt-1.5 w-full"
              autoFocus
              onKeyDown={(e) => {
                if (e.key === 'Enter' && keyName.trim() && selectedScopes.length > 0) {
                  submitCreate()
                }
              }}
            />
            <p className="mt-1.5 text-xs text-surface-500">
              Name it after where it will live, so you know what breaks if you revoke it.
            </p>
          </div>

          <div className="space-y-2">
            <p className="text-xs font-medium text-surface-300">Scopes</p>
            <p className="text-xs text-surface-500">
              Scopes limit what this key can do. A key without a scope gets a 403 when it tries that kind of action. Give it only what it needs.
            </p>
            {SCOPE_OPTIONS.map((option) => (
              <label key={option.value} className="flex items-start gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={selectedScopes.includes(option.value)}
                  onChange={() => toggleScope(option.value)}
                  className="mt-0.5 accent-primary-500"
                />
                <span>
                  <span className="text-sm text-surface-200">{option.label}</span>
                  <span className="text-xs text-surface-500">: {option.hint}</span>
                </span>
              </label>
            ))}
          </div>

          <div>
            <label htmlFor="api-key-expiry" className="text-xs font-medium text-surface-300">
              Expiration
            </label>
            <select
              id="api-key-expiry"
              value={expiry}
              onChange={(e) => setExpiry(e.target.value)}
              className="input-field mt-1.5 w-full sm:w-56"
            >
              {EXPIRY_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
            <p className="mt-1.5 text-xs text-surface-500">
              Expired keys stop working. You can create a replacement here any time.
            </p>
          </div>

          <div className="flex flex-wrap gap-3">
            <button
              onClick={submitCreate}
              disabled={!keyName.trim() || selectedScopes.length === 0 || createMutation.isPending}
              className="btn-primary"
            >
              {createMutation.isPending ? 'Creating...' : 'Create'}
            </button>
            <button onClick={() => setShowCreate(false)} className="btn-secondary">
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Show-once panel */}
      {createdKey && (
        <div className="glass-panel p-5 space-y-4 border-emerald-500/30 bg-emerald-500/5">
          <div className="flex items-center gap-2 text-emerald-400">
            <CheckCircleIcon size={18} />
            <h3 className="text-sm font-semibold">Save your key</h3>
          </div>
          <div className="bg-surface-950 rounded-xl p-4 border border-surface-700/50">
            <div className="flex items-center justify-between mb-2">
              <span className="text-xs text-surface-500 font-mono min-w-0 truncate">{createdKey.name}</span>
              <button
                onClick={() => setShowKey(!showKey)}
                className="text-surface-500 hover:text-surface-300 transition-colors"
                aria-label={showKey ? 'Hide key' : 'Show key'}
              >
                {showKey ? <EyeOffIcon size={14} /> : <EyeIcon size={14} />}
              </button>
            </div>
            <div className="flex items-center gap-2">
              <code className={cn(
                'flex-1 min-w-0 text-sm font-mono break-all',
                showKey ? 'text-surface-200' : 'text-surface-500 select-none',
              )}>
                {showKey ? createdKey.full_key : '••••••••••••••••••••••••••••••••'}
              </code>
              <button
                onClick={() => handleCopy(createdKey.full_key)}
                className="flex-shrink-0 flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs text-surface-400 hover:text-primary-400 hover:bg-primary-500/10 transition-all"
                title="Copy to clipboard"
              >
                {copied ? <CheckCircleIcon size={16} className="text-emerald-400" /> : <CopyIcon size={16} />}
                {copied ? 'Copied' : 'Copy'}
              </button>
            </div>
          </div>
          <p className="text-xs text-amber-400/80">
            This is the only time the full key is shown. Copy it into your secret manager
            now. If you lose it, revoke this key and create a new one.
          </p>
          <p className="text-xs text-surface-500">
            Scopes granted: {scopeNames(createdKey.scopes)}
            {' · '}
            {createdKey.expires_at
              ? `Expires ${formatDate(createdKey.expires_at)}`
              : 'Never expires'}
          </p>
          <button onClick={() => setCreatedKey(null)} className="btn-secondary">
            Done
          </button>
        </div>
      )}

      {/* Keys list */}
      <div className="glass-panel overflow-hidden">
        {isLoading ? (
          <div className="p-5">
            <SkeletonTable rows={3} />
          </div>
        ) : keyList.length === 0 ? (
          <EmptyState
            icon={<KeyIcon size={24} />}
            title="No API keys yet"
            description="Use Create key above to make one for programmatic access, an MCP client, or the GraphQL API."
          />
        ) : activeKeys.length === 0 ? (
          <p className="px-5 py-4 text-sm text-surface-500">
            No active keys. Create a new one above.
          </p>
        ) : (
          <div>{activeKeys.map(renderKeyRow)}</div>
        )}
      </div>

      {revokedKeys.length > 0 && (
        <div className="space-y-2">
          <h4 className="text-xs font-semibold uppercase tracking-wide text-surface-500">
            Revoked keys
          </h4>
          <div className="glass-panel overflow-hidden">
            <div>{revokedKeys.map(renderKeyRow)}</div>
          </div>
        </div>
      )}

      <p className="text-xs text-surface-500">
        Every key and secret in one place: <Link to="/keys" className="text-primary-400 hover:text-primary-300">Keys &amp; Secrets</Link> explains which kind goes where.
      </p>

      {/* Connect instructions are secondary: below the keys, with no
          second create button. The one Create key button at the top
          is the only way in, so nothing here can look broken. */}
      <div className="space-y-3">
        <h3 className="text-sm font-semibold text-surface-200">Connect a client</h3>
        <McpServerSection createdKey={createdKey?.full_key ?? null} />
      </div>
    </div>
  )
}
