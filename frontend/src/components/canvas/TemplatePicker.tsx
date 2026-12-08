import { useState } from 'react'
import CreateModal from '@/components/CreateModal'
import { CANVAS_TEMPLATES, type CanvasTemplate } from './templates'

/**
 * Start-from-template picker (C8). Applying a template replaces the
 * canvas (one undo away); when the workflow's trigger differs from the
 * template's, the picker says so and the apply also switches the
 * workflow's trigger, so the template's trigger refs resolve.
 */
export default function TemplatePicker({
  triggerType,
  hasNodes,
  onApply,
  onClose,
}: {
  triggerType: string
  hasNodes: boolean
  onApply: (template: CanvasTemplate) => void
  onClose: () => void
}) {
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const selected = CANVAS_TEMPLATES.find((t) => t.id === selectedId) || null
  const triggerMismatch =
    selected && selected.triggerType !== (triggerType || 'manual').toLowerCase()

  return (
    <CreateModal
      title="Start from a template"
      subtitle="Pick a starting point, then bind your agents and swap in your own targets."
      onClose={onClose}
      wide
      testId="template-picker"
    >
      <div className="space-y-2">
        {CANVAS_TEMPLATES.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setSelectedId(t.id)}
            data-testid={`template-${t.id}`}
            className={`w-full text-left rounded-xl border px-4 py-3 transition-colors ${
              selectedId === t.id
                ? 'border-primary-400 bg-primary-500/10'
                : 'border-surface-700/60 bg-surface-800/50 hover:border-surface-600'
            }`}
          >
            <span className="flex items-center gap-2">
              <span className="text-sm font-medium">{t.name}</span>
              <span className="text-[10px] font-semibold text-amber-400 bg-amber-500/10 border border-amber-500/20 rounded-full px-2 py-0.5 uppercase">
                {t.triggerType} trigger
              </span>
            </span>
            <span className="block text-xs text-surface-400 mt-1">{t.description}</span>
            <span className="block text-xs text-surface-500 mt-1.5">
              Needs: {t.needs.join('; ')}.
            </span>
          </button>
        ))}
      </div>
      {selected && triggerMismatch && (
        <p className="text-xs text-amber-400 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2" data-testid="template-trigger-warning">
          This template is built for a {selected.triggerType} trigger, but this workflow is{' '}
          {(triggerType || 'manual').toLowerCase()}. Applying it switches the workflow to a{' '}
          {selected.triggerType} trigger
          {selected.triggerConfig ? ' with the form fields the template needs' : ''}.
        </p>
      )}
      {selected && hasNodes && (
        <p className="text-xs text-amber-400 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2" data-testid="template-replace-warning">
          Replace current nodes? This replaces the current canvas. Undo brings it back.
        </p>
      )}
      <div className="flex gap-3 pt-2">
        <button type="button" onClick={onClose} className="btn-secondary flex-1">
          Cancel
        </button>
        <button
          type="button"
          disabled={!selected}
          onClick={() => selected && onApply(selected)}
          className="btn-primary flex-1 disabled:opacity-40"
          data-testid="template-apply"
        >
          {selected && hasNodes ? 'Replace canvas' : 'Use template'}
        </button>
      </div>
    </CreateModal>
  )
}
