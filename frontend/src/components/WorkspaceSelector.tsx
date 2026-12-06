import { useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { CheckIcon, ChevronDownIcon, PlusIcon, SettingsIcon } from '@/components/Icons'
import { useEffect, useState } from 'react'
import api from '@/services/api'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useDemoWorkspace } from '@/hooks/useDemoWorkspace'
import { useIsGuest } from '@/utils/guest'
import { cn } from '@/utils/cn'

export default function WorkspaceSelector() {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const { selectedWorkspaceId, selectedWorkspaceName, setSelectedWorkspace } = useWorkspaceStore()
  const isGuest = useIsGuest()

  // Signed-in only: guests have no workspace list, and firing this as a
  // guest just 401s against an endpoint that can never return data for
  // them. Their only workspace is the demo one, merged in below.
  const { data: workspaces } = useQuery({
    queryKey: ['workspaces'],
    queryFn: () => api.get('/workspaces/').then((r) => r.data),
    enabled: !isGuest,
  })

  // The public demo workspace is not a membership, so GET /workspaces
  // never lists it. Guests have no workspace list, so for them the
  // demo is merged in here as their only workspace. A signed-in user
  // never sees it: the merge is guest-only, and the hook only fetches
  // for guests, so a stale cached demo entry cannot leak into a
  // signed-in list either. Copy first: the query data array is shared
  // cache, and pushing into it would make the demo look like a
  // membership to every reader (Layout's heal check uses membership
  // to tell a stale selection apart from a real one).
  const { data: demoWorkspace } = useDemoWorkspace()
  const list: { id: string; name: string; is_demo?: boolean }[] = [...(Array.isArray(workspaces) ? workspaces : [])]
  if (isGuest && demoWorkspace?.id && !list.some((ws) => ws.id === demoWorkspace.id)) {
    list.push({ id: demoWorkspace.id, name: demoWorkspace.name, is_demo: true })
  }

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

  if (list.length === 0) return null

  // Switching workspace always lands on that workspace's dashboard,
  // even from another page - never leave the old page behind with the
  // workspace silently changed underneath it.
  const handleSelect = (ws: { id: string; name: string }) => {
    setSelectedWorkspace(ws.id, ws.name, isGuest ? 'guest' : 'signed-in')
    setOpen(false)
    navigate('/')
  }

  return (
    <div className="relative flex items-center gap-1.5">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-2 px-3 py-2 rounded-xl bg-surface-800 border border-surface-700/50 hover:border-surface-600 text-sm text-surface-200 transition-all duration-200"
      >
        <span className="truncate max-w-[160px]">
          {selectedWorkspaceName || 'Select workspace'}
        </span>
        <ChevronDownIcon size={14} className="text-surface-500 flex-shrink-0" />
      </button>

      {/* Workspace settings: opens the current workspace's management
          page (rename, members, delete). Only when a workspace is
          selected. The demo workspace stays read-only there - its
          management actions already 403, nothing here makes it editable. */}
      {selectedWorkspaceId && (
        <button
          onClick={() => navigate(`/workspaces/${selectedWorkspaceId}`)}
          className="w-9 h-9 flex-shrink-0 flex items-center justify-center rounded-xl bg-surface-800 border border-surface-700/50 hover:border-surface-600 text-surface-400 hover:text-surface-200 transition-all duration-200"
          title="Workspace settings"
          aria-label="Workspace settings"
        >
          <SettingsIcon size={15} />
        </button>
      )}

      {open && (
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
