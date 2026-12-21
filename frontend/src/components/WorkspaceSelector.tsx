import { useLocation, useNavigate } from 'react-router-dom'
import { CheckIcon, ChevronDownIcon, PlusIcon, SettingsIcon } from '@/components/Icons'
import { useEffect, useState } from 'react'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useSelectedWorkspace, useWorkspaceListState } from '@/api/workspaces'
import { useIsGuest } from '@/utils/guest'
import { cn } from '@/utils/cn'

export default function WorkspaceSelector() {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const location = useLocation()
  const { id: selectedWorkspaceId, name: selectedWorkspaceName } = useSelectedWorkspace()
  const { setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()

  // One list for every switcher: the user's own workspaces, plus the
  // public demo workspace merged in for guests only. The name above is
  // derived from the same list, not stored (T23 F3).
  const { list, isLoading, isError, refetch } = useWorkspaceListState()

  // Escape closes the dropdown: it has no key handler, so once open it
  // only closed by picking a workspace (outside clicks hit the overlay).
  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open])

  // Same rule as the sidebar switcher: a failed or still-loading
  // list hides nothing when a workspace is selected. The button shows
  // the last-known name from the store and its dropdown stays shut
  // until the list is back.
  const listEmpty = list.length === 0
  // The switcher never vanishes: with no selection and an empty list
  // it shows a loading state while the list is in flight and a retry
  // state once it has failed, so the header and the workspace gate
  // always have a way to pick a workspace. Returning null here used
  // to strand a signed-in user on "Select a workspace" with no
  // selector anywhere on the page (and took the switcher out of the
  // header too).
  if (listEmpty && !selectedWorkspaceId) {
    return (
      <div className="relative flex items-center gap-1.5">
        <button
          onClick={() => { if (isError) refetch() }}
          disabled={!isError}
          className="flex items-center gap-2 px-3 h-9 rounded-xl bg-surface-800 border border-surface-700/50 hover:border-surface-600 text-sm text-surface-200 transition-all duration-200"
          title={isLoading ? 'Loading workspaces…' : isError ? 'Workspace list failed to load - click to retry' : 'You have no workspaces yet'}
        >
          {isLoading && <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" />}
          <span className="truncate max-w-[160px]">
            {isLoading ? 'Loading workspaces…' : isError ? 'Workspaces unavailable - retry' : 'No workspaces yet'}
          </span>
          {!isLoading && <ChevronDownIcon size={14} className="text-surface-500 flex-shrink-0" />}
        </button>
      </div>
    )
  }

  // Switching workspace stays on the same page: every page reads the
  // selected workspace from the store and refetches under it, so
  // navigating away just loses the user's place. Only a
  // workspace-scoped URL carries the old workspace id, so only that
  // needs rewriting to the new one.
  const handleSelect = (ws: { id: string; name: string }) => {
    setSelectedWorkspace(ws.id, isGuest ? 'guest' : 'signed-in', ws.name)
    setOpen(false)
    const scoped = location.pathname.match(/^\/workspaces\/[^/]+(\/.*)?$/)
    if (scoped) {
      navigate(`/workspaces/${ws.id}${scoped[1] ?? ''}`)
    }
  }

  return (
    <div className="relative flex items-center gap-1.5">
      <button
        onClick={() => setOpen(!open)}
        disabled={listEmpty}
        className="flex items-center gap-2 px-3 h-9 rounded-xl bg-surface-800 border border-surface-700/50 hover:border-surface-600 text-sm text-surface-200 transition-all duration-200"
        title={listEmpty ? 'Workspace list unavailable right now' : undefined}
      >
        <span className="truncate max-w-[160px]">
          {selectedWorkspaceName || 'Select workspace'}
        </span>
        <ChevronDownIcon size={14} className="text-surface-500 flex-shrink-0" />
      </button>

      {/* Workspace members & details: opens the current workspace's
          management page (members, invites, rename). Only when a
          workspace is selected. The demo workspace stays read-only
          there - its management actions already 403, nothing here
          makes it editable. */}
      {selectedWorkspaceId && !isGuest && (
        <button
          onClick={() => navigate(`/workspaces/${selectedWorkspaceId}`)}
          className="w-9 h-9 flex-shrink-0 flex items-center justify-center rounded-xl bg-surface-800 border border-surface-700/50 hover:border-surface-600 text-surface-400 hover:text-surface-200 transition-all duration-200"
          title="Workspace members & details"
          aria-label="Workspace members & details"
        >
          <SettingsIcon size={15} />
        </button>
      )}

      {open && !listEmpty && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute top-full left-0 mt-1 w-56 max-h-60 overflow-y-auto z-20 solid-panel p-1 shadow-xl">
            {list.map((ws) => (
              <button
                key={ws.id}
                onClick={() => handleSelect(ws)}
                className={cn(
                  'w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm transition-all duration-150',
                  selectedWorkspaceId === ws.id
                    ? 'bg-primary-500/10 text-primary-400'
                    : 'text-surface-300 hover:bg-surface-800',
                )}
              >
                <span className="flex-1 text-left truncate">{ws.name}</span>
                {ws.is_demo && <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex-shrink-0">demo</span>}
                {selectedWorkspaceId === ws.id && <CheckIcon size={14} className="flex-shrink-0" />}
              </button>
            ))}
            <div className="border-t border-surface-700/50 mt-1 pt-1">
              {/* Guests see demo only: no workspace creation anywhere. */}
              {!isGuest && (
                <button
                  onClick={() => {
                    setOpen(false)
                    // ?new=1 opens the same CreateModal the /workspaces
                    // page uses, instead of landing on the list first.
                    navigate('/workspaces?new=1')
                  }}
                  className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-surface-300 hover:bg-surface-800 transition-all duration-150"
                >
                  <PlusIcon size={14} className="flex-shrink-0" />
                  <span className="flex-1 text-left">New workspace</span>
                </button>
              )}
              <button
                onClick={() => {
                  setOpen(false)
                  navigate('/workspaces')
                }}
                className="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-sm text-surface-300 hover:bg-surface-800 transition-all duration-150"
              >
                <span className="flex-1 text-left">View all workspaces</span>
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}
