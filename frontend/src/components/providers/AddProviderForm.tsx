import { useState } from 'react'
import { AlertTriangleIcon, CheckIcon, EyeIcon, EyeOffIcon, KeyIcon, PlusIcon } from '@/components/Icons'
import { ProviderIcon } from '@/components/ProviderIcon'
import { cn } from '@/utils/cn'
import { PROVIDER_PRESETS, type AddStatus, type ProviderPreset } from '@/components/providers/types'
import CustomProviderForm from '@/components/providers/CustomProviderForm'

interface AddProviderFormProps {
  apiKeyInput: string
  onApiKeyChange: (value: string) => void
  keyInputRef: { current: HTMLInputElement | null }
  preset: ProviderPreset | null
  onPresetToggle: (preset: ProviderPreset) => void
  customMode: boolean
  onCustomToggle: () => void
  addStatus: AddStatus
  addResult: { label: string; provider: string; color: string } | null
  addError: string
  onAdd: () => void
}

/** The one add-provider panel: pick a preset or Custom, then add the key.
 *
 * One entry point, following the pattern Open WebUI, Dify and AnythingLLM
 * use: Custom is an option in the same picker, not a second form. Picking
 * a preset keeps the quick-add (paste key, auto-detect); picking Custom
 * reveals the name / base URL / key / default model fields in this card.
 */
export default function AddProviderForm({
  apiKeyInput, onApiKeyChange, keyInputRef, preset, onPresetToggle,
  customMode, onCustomToggle, addStatus, addResult, addError, onAdd,
}: AddProviderFormProps) {
  // The pasted key is masked like every other key field in the app
  // (custom form, update-key form): a pasted key in clear text stays
  // visible on screen, in screenshots and to anyone looking over a
  // shoulder, for the whole Detecting/Saving wait.
  const [showKey, setShowKey] = useState(false)
  return (
    <div className={cn(
      'glass-panel p-5 transition-all duration-300',
      addStatus === 'done' && 'border-emerald-500/30',
    )}>
      <div className="flex items-center gap-3 mb-3">
        <div className={cn(
          'w-10 h-10 rounded-xl flex items-center justify-center shadow-lg transition-all duration-500',
          addStatus === 'done'
            ? 'bg-gradient-to-br from-emerald-500 to-emerald-700'
            : 'bg-gradient-to-br from-primary-500 to-primary-700',
        )}>
          {addStatus === 'done' ? <CheckIcon size={18} className="text-white" /> : <KeyIcon size={18} className="text-white" />}
        </div>
        <div>
          <h2 className="font-semibold text-sm">Add Provider</h2>
          <p className="text-xs text-surface-500">
            {customMode
              ? 'Any OpenAI-compatible endpoint: your own gateway, Ollama, vLLM, OpenRouter, anything with a /v1 API.'
              : 'Paste your API key and click the button'}
          </p>
        </div>
      </div>

      {/* One-click provider presets, plus Custom in the same picker */}
      <div className="flex flex-wrap items-center gap-1.5 mb-3">
        <span className="text-[11px] text-surface-500 mr-1">Quick add:</span>
        {PROVIDER_PRESETS.map((p) => (
          <button
            key={p.provider}
            onClick={() => onPresetToggle(p)}
            className={cn(
              'px-2.5 py-1 rounded-full text-[11px] font-medium border transition-all duration-150',
              preset?.provider === p.provider
                ? 'bg-primary-500/15 text-primary-300 border-primary-500/40'
                : 'bg-surface-800/60 text-surface-400 border-surface-700/40 hover:text-surface-200 hover:border-surface-600/60',
            )}
            title={`${p.label} · default model ${p.default_model}`}
          >
            {preset?.provider === p.provider && <CheckIcon size={10} className="inline mr-1" />}
            {p.label}
          </button>
        ))}
        <button
          onClick={onCustomToggle}
          className={cn(
            'px-2.5 py-1 rounded-full text-[11px] font-medium border transition-all duration-150',
            customMode
              ? 'bg-primary-500/15 text-primary-300 border-primary-500/40'
              : 'bg-surface-800/60 text-surface-400 border-surface-700/40 hover:text-surface-200 hover:border-surface-600/60',
          )}
          title="Any OpenAI-compatible endpoint: your own gateway, Ollama, vLLM, OpenRouter, anything with a /v1 API"
        >
          {customMode && <CheckIcon size={10} className="inline mr-1" />}
          Custom
        </button>
      </div>

      {customMode ? (
        <CustomProviderForm embedded />
      ) : (
        <div className="flex flex-col sm:flex-row gap-3">
          <div className="relative flex-1 min-w-0">
            <input
              ref={keyInputRef}
              type={showKey ? 'text' : 'password'}
              value={apiKeyInput}
              onChange={(e) => onApiKeyChange(e.target.value)}
              placeholder="Paste your API key here..."
              className={cn(
                'input-field w-full font-mono text-sm transition-all pr-10',
                addStatus === 'done' && 'border-emerald-500/50 bg-emerald-500/5',
                addStatus === 'error' && 'border-red-500/50',
              )}
              autoComplete="off"
              spellCheck={false}
              disabled={addStatus === 'detecting' || addStatus === 'saving'}
            />
            <button
              type="button"
              onClick={() => setShowKey((v) => !v)}
              aria-label={showKey ? 'Hide API key' : 'Show API key'}
              title={showKey ? 'Hide API key' : 'Show API key'}
              className="absolute right-3 top-1/2 -translate-y-1/2 text-surface-500 hover:text-surface-300"
            >
              {showKey ? <EyeOffIcon size={14} /> : <EyeIcon size={14} />}
            </button>
          </div>
          <button
            onClick={onAdd}
            disabled={!apiKeyInput.trim() || addStatus === 'detecting' || addStatus === 'saving'}
            className="btn-primary flex items-center gap-2 whitespace-nowrap w-full sm:w-auto sm:min-w-[120px] justify-center"
          >
            {addStatus === 'detecting' || addStatus === 'saving' ? (
              <>
                <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
                {addStatus === 'detecting' ? 'Detecting...' : 'Saving...'}
              </>
            ) : (
              <>
                <PlusIcon size={16} />
                {preset ? `Add ${preset.label}` : 'Add Provider'}
              </>
            )}
          </button>
        </div>
      )}

      {/* Status messages */}
      {addStatus === 'done' && addResult && (
        <div className="mt-3 flex items-center gap-3 px-4 py-3 rounded-xl bg-emerald-500/10 border border-emerald-500/20 animate-slide-in-right">
          <div className={cn('w-8 h-8 rounded-lg bg-gradient-to-br flex items-center justify-center shadow-sm', addResult.color)}>
            <ProviderIcon icon={addResult.provider} size={14} />
          </div>
          <div className="flex-1 min-w-0">
            <p className="text-sm font-medium text-emerald-400">{addResult.label}</p>
            <p className="text-xs text-emerald-500/70">Configured! Testing connection...</p>
          </div>
        </div>
      )}

      {addStatus === 'error' && (
        <div className="mt-3 flex items-center gap-2 px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/20 text-sm text-red-400">
          <AlertTriangleIcon size={16} />
          <span>{addError}</span>
        </div>
      )}
    </div>
  )
}
