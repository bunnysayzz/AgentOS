import { useEffect, useState } from 'react'

/** Keyboard shortcuts help (#472): press ? anywhere outside a text
 * field, or pick it in the command palette. Lists only keys that
 * actually work today. */
const SHORTCUTS: [string, string][] = [
  ['Ctrl/Cmd + K', 'Open the command palette'],
  ['?', 'This shortcuts help'],
  ['Esc', 'Close dialog, palette or panel'],
  ['Ctrl/Cmd + D', 'Duplicate the selected canvas node'],
  ['Ctrl/Cmd + C / V', 'Copy and paste a canvas node'],
  ['Arrow keys', 'Nudge the selected canvas node'],
  ['Enter', 'Send the chat message'],
  ['Shift + Enter', 'New line in chat'],
]

export function openShortcutsHelp() {
  window.dispatchEvent(new Event('agentos:shortcuts'))
}

export default function ShortcutsHelp() {
  const [open, setOpen] = useState(false)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
      if (e.key !== '?' || e.metaKey || e.ctrlKey || e.altKey) return
      const target = e.target as HTMLElement | null
      const tag = target?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) return
      e.preventDefault()
      setOpen((v) => !v)
    }
    const onOpen = () => setOpen(true)
    window.addEventListener('keydown', onKey)
    window.addEventListener('agentos:shortcuts', onOpen)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('agentos:shortcuts', onOpen)
    }
  }, [])

  if (!open) return null
  return (
    <div className="fixed inset-0 z-[95] flex items-center justify-center px-4" role="dialog" aria-label="Keyboard shortcuts">
      <div className="absolute inset-0 bg-black/60" onClick={() => setOpen(false)} />
      <div className="relative w-full max-w-md solid-panel p-5 shadow-2xl">
        <div className="flex items-center justify-between mb-3">
          <h2 className="font-medium">Keyboard shortcuts</h2>
          <button type="button" className="btn-secondary text-xs px-2 py-1" onClick={() => setOpen(false)}>Close</button>
        </div>
        <dl className="space-y-2 text-sm">
          {SHORTCUTS.map(([keys, label]) => (
            <div key={keys} className="flex items-center justify-between gap-4">
              <dt><kbd className="px-1.5 py-0.5 rounded border border-surface-600/40 bg-surface-800 text-xs">{keys}</kbd></dt>
              <dd className="text-surface-400 text-right">{label}</dd>
            </div>
          ))}
        </dl>
      </div>
    </div>
  )
}
