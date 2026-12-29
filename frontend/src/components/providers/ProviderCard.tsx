import { formatDateTime } from '@/utils/datetime'
import { useState } from 'react'
import {
  CheckIcon, EyeIcon, EyeOffIcon, KeyIcon, RefreshCwIcon, Trash2Icon, XIcon,
} from '@/components/Icons'
import { ProviderIcon } from '@/components/ProviderIcon'
import { cn } from '@/utils/cn'
import type { ProviderConfig, TestResult } from '@/components/providers/types'

interface ProviderCardProps {
  config: ProviderConfig
  label: string
  color: string
  testResult?: TestResult
  editOpen: boolean
  showPassword: boolean
  savePending: boolean
  testPending: boolean
  onTest: (provider: string) => void
  onDelete: (provider: string) => void
  onToggleEdit: (provider: string) => void
  onTogglePassword: (provider: string) => void
  onSave: (provider: string, apiKey: string) => void
}

/** One configured provider row, with its inline update-key form. */
export default function ProviderCard({
  config, label, color, testResult, editOpen, showPassword, savePending, testPending,
  onTest, onDelete, onToggleEdit, onTogglePassword, onSave,
}: ProviderCardProps) {
  const providerId = config.provider
  const model = config.default_model || 'auto'

  return (
    <div className="glass-panel overflow-hidden transition-all duration-200 hover:border-surface-600/50">
      <div className="p-4">
        <div className="flex items-start justify-between">
          <div className="flex items-center gap-3 min-w-0 flex-1">
            <div className={cn('w-10 h-10 rounded-xl bg-gradient-to-br flex items-center justify-center flex-shrink-0 shadow-md', color)}>
              <ProviderIcon icon={providerId} size={16} />
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <h3 className="font-semibold text-sm">{label}</h3>
                {config.is_configured && (
                  <span className={cn(
                    'text-[10px] font-medium rounded-full px-2 py-0.5 flex items-center gap-1 border',
                    config.health === 'healthy'
                      ? 'text-emerald-400 bg-emerald-500/10 border-emerald-500/20'
                      : config.health === 'error'
                        ? 'text-red-400 bg-red-500/10 border-red-500/20'
                        : 'text-amber-400 bg-amber-500/10 border-amber-500/20',
                  )}>
                    {config.health === 'healthy' ? <><CheckIcon size={8} />Healthy</>
                      : config.health === 'error' ? 'Key failing'
                      : config.health === 'stale' ? 'Stale, test again'
                      : 'Not tested yet'}
                  </span>
                )}
              </div>
              <p className="text-xs text-surface-500 mt-0.5">
                Model: <span className="font-mono text-surface-400">{model}</span>
                {config.key_hint && (
                  <> · Key: <span className="font-mono text-surface-400">{config.key_hint}</span></>
                )}
              </p>
              <p className="text-xs text-surface-500 mt-0.5">
                {config.last_tested_at
                  ? `Last checked ${formatDateTime(config.last_tested_at)}`
                  : 'Never checked. Use the test button to verify this key.'}
              </p>
              {config.last_error && (
                <p className="text-xs text-red-400 mt-1">{config.last_error}</p>
              )}
            </div>

            <div className="flex items-center gap-1.5 flex-shrink-0">
              <button
                onClick={() => onTest(providerId)}
                disabled={testPending}
                className="btn-secondary text-xs py-1.5 px-2.5 flex items-center gap-1"
                title="Test connection"
              >
                <RefreshCwIcon size={12} />
              </button>
              <button
                onClick={() => onDelete(providerId)}
                className="btn-secondary text-xs py-1.5 px-2.5 text-red-400 hover:text-red-300 flex items-center gap-1"
              >
                <Trash2Icon size={12} />
              </button>
              <button
                onClick={() => onToggleEdit(providerId)}
                className={cn('btn-primary text-xs py-1.5 px-3 flex items-center gap-1.5', editOpen && 'bg-red-500 hover:bg-red-600')}
              >
                {editOpen ? <XIcon size={12} /> : <KeyIcon size={12} />}
                {editOpen ? 'Close' : 'Update'}
              </button>
            </div>
          </div>
        </div>

        {testResult && (
          <div className={cn('mt-2 px-3 py-1.5 rounded-lg text-xs flex items-center gap-1.5', testResult.success ? 'bg-emerald-500/10 text-emerald-400' : 'bg-red-500/10 text-red-400')}>
            {testResult.success ? <CheckIcon size={12} /> : <XIcon size={12} />}
            {testResult.message}
          </div>
        )}

        {editOpen && (
          <div className="mt-3 pt-3 border-t border-surface-700/30">
            <UpdateKeyForm
              showPassword={showPassword}
              onTogglePassword={() => onTogglePassword(providerId)}
              onSave={(apiKey) => onSave(providerId, apiKey)}
              isPending={savePending}
            />
          </div>
        )}
      </div>
    </div>
  )
}

function UpdateKeyForm({ showPassword, onTogglePassword, onSave, isPending }: {
  showPassword: boolean
  onTogglePassword: () => void
  onSave: (key: string) => void
  isPending: boolean
}) {
  const [key, setKey] = useState('')
  return (
    <div className="flex gap-2">
      <div className="relative flex-1">
        <input type={showPassword ? 'text' : 'password'} placeholder="Enter new API key..." value={key}
          onChange={(e) => setKey(e.target.value)} className="input-field w-full font-mono text-sm pr-10" />
        <button type="button" onClick={onTogglePassword} aria-label="Show or hide API key" className="absolute right-3 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300">
          {showPassword ? <EyeOffIcon size={14} /> : <EyeIcon size={14} />}
        </button>
      </div>
      <button onClick={() => onSave(key)} disabled={isPending || !key.trim()} className="btn-primary flex items-center gap-1.5 text-sm">
        {isPending ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <CheckIcon size={14} />}
        Save
      </button>
    </div>
  )
}
