import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { create } from 'zustand'
import { useAuthStore } from '@/stores/authStore'
import { useWorkspaceStore } from '@/stores/workspaceStore'
import { useWorkspaceList } from '@/api/workspaces'
import { useIsGuest } from '@/utils/guest'
import { cn } from '@/utils/cn'
import {
  SearchIcon, UsersIcon, BotIcon, WorkflowIcon, BrainIcon, WrenchIcon,
  CpuIcon, FileTextIcon, KeyIcon, ArchiveIcon, GitBranchIcon, ActivityIcon,
  GlobeIcon, DashboardIcon, PlusIcon, ArrowRightIcon, LayersIcon, LinkIcon,
  BarChart3Icon, ClipboardCheckIcon, TrendingUpIcon, ServerIcon, WalletIcon, WebhookIcon, UserIcon, UserPlusIcon, PlayIcon, ShieldCheckIcon,
  ScrollTextIcon, TrashIcon,
} from '@/components/Icons'
import type { IconProps } from '@/components/Icons'

// ─── Open/close state (module-level so any component can trigger it) ──
interface PaletteState {
  isOpen: boolean
  open: () => void
  close: () => void
}

export const useCommandPalette = create<PaletteState>((set) => ({
  isOpen: false,
  open: () => set({ isOpen: true }),
  close: () => set({ isOpen: false }),
}))

interface CmdItem {
  id: string
  label: string
  hint?: string
  icon: React.FC<{ size?: number; className?: string }>
  action: () => void
  group: string
  keywords?: string
  score: number
}

// ─── Nav destinations (grouped, industry-style) ─────────────────────
const NAV: { group: string; items: { label: string; path: string; icon: React.FC<IconProps>; keywords?: string; superuserOnly?: boolean; signedInOnly?: boolean }[] }[] = [
  {
    group: 'Overview',
    items: [
      { label: 'Dashboard', path: '/dashboard', icon: DashboardIcon, keywords: 'home overview get started setup' },
      { label: 'Starter pack', path: '/dashboard', icon: PlayIcon, keywords: 'starter pack weather currency qr morning brief install setup' },
      { label: 'Approvals', path: '/approvals', icon: ShieldCheckIcon, keywords: 'approvals approve pending inbox decision waiting four eyes', signedInOnly: true },
      { label: 'Workspaces', path: '/workspaces', icon: UsersIcon, keywords: 'project team org' },
      { label: 'My invites', path: '/invites', icon: UserPlusIcon, keywords: 'invite team join accept' },
      { label: 'Members', path: '/members', icon: UsersIcon, keywords: 'members roles remove revoke access rbac people' },
      { label: 'Gallery', path: '/gallery', icon: GlobeIcon, keywords: 'public agents templates usecase demo ticket support hero' },
    ],
  },
  {
    group: 'Build',
    items: [
      { label: 'Agents', path: '/agents', icon: BotIcon, keywords: 'ai assistant bot usecase demo support hero code reviewer' },
      { label: 'Agent Teams', path: '/teams', icon: UsersIcon, keywords: 'team multi-agent group coordinate' },
      { label: 'Orchestrators', path: '/orchestrators', icon: GitBranchIcon, keywords: 'orchestrator multi-agent strategy supervisor' },
      { label: 'Workflows', path: '/workflows', icon: WorkflowIcon, keywords: 'automation dag pipeline usecase ticket triage approval slack' },
      { label: 'Prompts', path: '/prompts', icon: FileTextIcon, keywords: 'template prompt registry' },
      { label: 'Tools', path: '/tools', icon: WrenchIcon, keywords: 'functions mcp webhook' },
      { label: 'MCP', path: '/mcp', icon: CpuIcon, keywords: 'mcp servers external connect tools agents' },
      { label: 'Connectors', path: '/connectors', icon: LinkIcon, keywords: 'connectors apps integrations slack github notion connect api key' },
    ],
  },
  {
    group: 'Data',
    items: [
      { label: 'Memory', path: '/memory', icon: BrainIcon, keywords: 'session context recall' },
      { label: 'Knowledge', path: '/knowledge', icon: BrainIcon, keywords: 'knowledge documents citations semantic search refund policy' },
      { label: 'Artifacts', path: '/artifacts', icon: ArchiveIcon, keywords: 'files assets versions' },
      { label: 'Graphs', path: '/graphs', icon: GitBranchIcon, keywords: 'execution traces nodes' },
      { label: 'Telemetry', path: '/telemetry', icon: ActivityIcon, keywords: 'events logs metrics traces' },
      { label: 'Audit log', path: '/telemetry?tab=audit', icon: ShieldCheckIcon, keywords: 'audit audit log audit chain export verify trail' },
      { label: 'Logs', path: '/logs', icon: ScrollTextIcon, keywords: 'logs tail live stream component severity' },
      { label: 'Trash', path: '/trash', icon: TrashIcon, keywords: 'trash deleted restore recover bin', signedInOnly: true },
    ],
  },
  {
    group: 'Test & Ship',
    items: [
      { label: 'Playground', path: '/playground', icon: PlayIcon, keywords: 'playground test agent team chat run trace' },
      { label: 'Evaluations', path: '/evaluations', icon: BarChart3Icon, keywords: 'eval suites test cases regression scoring' },
      { label: 'Review Queue', path: '/quality', icon: ClipboardCheckIcon, keywords: 'annotation queue review thumbs online eval alert rules quality' },
      { label: 'A/B Testing', path: '/ab-testing', icon: TrendingUpIcon, keywords: 'split test variants experiment prompts' },
      { label: 'Infrastructure', path: '/iac', icon: ServerIcon, keywords: 'iac manifest yaml import export infrastructure' },
      { label: 'Webhook Debugger', path: '/webhook-debugger', icon: WebhookIcon, keywords: 'webhook debug test logs retry' },
      { label: 'Budget', path: '/budget', icon: WalletIcon, keywords: 'budget spend cost limit' },
    ],
  },
  {
    group: 'Settings',
    items: [
      { label: 'Settings', path: '/settings', icon: UserIcon, keywords: 'account user profile settings' },
      // Backup lives on the superuser Admin page, but the entry is
      // not superuser-gated (#462): a non-superuser searching backup
      // used to get Dashboard/Gallery noise and no way to learn
      // where backup lives. The Admin page itself explains the gate.
      { label: 'Backup and restore', path: '/admin', icon: ArchiveIcon, keywords: 'backup restore offsite export download snapshot' },
      { label: 'Admin', path: '/admin', icon: ServerIcon, keywords: 'admin instance deployment settings key rotation', superuserOnly: true },
      { label: 'Providers', path: '/providers', icon: GlobeIcon, keywords: 'api keys openai anthropic' },
      { label: 'API Keys', path: '/settings?tab=api-keys', icon: KeyIcon, keywords: 'tokens programmatic access ag-ui sse graphql mcp connect agent' },
      { label: 'Secrets', path: '/secrets', icon: KeyIcon, keywords: 'credentials vault' },
    ],
  },
]

function normalize(text: string): string {
  return text.toLowerCase().replace(/[-_]+/g, ' ').replace(/\s+/g, ' ').trim()
}

function isSubsequence(query: string, haystack: string): boolean {
  let i = 0
  for (const ch of query) {
    i = haystack.indexOf(ch, i)
    if (i === -1) return false
    i++
  }
  return true
}

/**
 * Rank one palette entry for a query (#456). Higher wins, -1 means
 * no match. Tiers: exact label, label prefix, label word prefix,
 * label substring, keyword substring, subsequence. Before this,
 * every fuzzy match was equal and group order decided the
 * highlight, so "Agents" highlighted an Overview entry whose
 * keywords merely contained the word.
 */
export function scorePaletteItem(query: string, label: string, keywords = ''): number {
  const q = normalize(query)
  if (!q) return 0
  const name = normalize(label)
  const words = normalize(keywords)
  if (name === q) return 100
  if (name.startsWith(q)) return 80
  if (name.split(' ').some((word) => word.startsWith(q))) return 70
  if (name.includes(q)) return 60
  if (words.includes(q)) return 50
  if (isSubsequence(q, name)) return 20
  if (isSubsequence(q, `${name} ${words}`)) return 10
  return -1
}

export default function CommandPalette() {
  const isOpen = useCommandPalette((s) => s.isOpen)
  const paletteClose = useCommandPalette((s) => s.close)
  const paletteOpen = useCommandPalette((s) => s.open)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const navigate = useNavigate()
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  // Last mouse position seen anywhere in the palette. A mouse-move
  // with unchanged coordinates is the list re-rendering under a
  // stationary cursor, not the user aiming at an option (#462).
  const lastMouseRef = useRef<{ x: number; y: number } | null>(null)
  const { setSelectedWorkspace, selectedWorkspaceId } = useWorkspaceStore()
  // Admin Settings is superuser-only, same gate as the sidebar Admin
  // button and the page itself. CmdK used to omit it entirely, so the
  // page was only reachable by typing the URL.
  const isSuperuser = useAuthStore((s) => s.user?.isSuperuser)

  // Workspaces for jump-to (fetched lazily once the palette opens).
  // One list for every switcher: the user's own workspaces, plus the
  // public demo workspace merged in for guests only. Signed-in only
  // for the own list: a guest opening the palette must not fire the
  // user-only list endpoint (it 401s and can never return data for them).
  const isGuest = useIsGuest()
  const wsWithDemo = useWorkspaceList({ enabled: isOpen, staleTime: 60_000 })

  // ─── Keyboard: open/close ───────────────────────────────
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        paletteOpen()
      }
      if (e.key === 'Escape') paletteClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [paletteOpen, paletteClose])

  // Reset query + scroll when opening
  useEffect(() => {
    if (isOpen) {
      setQuery('')
      setActive(0)
      setTimeout(() => inputRef.current?.focus(), 10)
    }
  }, [isOpen])

  const close = () => paletteClose()

  // ─── Build the item list ─────────────────────────────────
  const items = useMemo<CmdItem[]>(() => {
    const navItems: CmdItem[] = []
    for (const group of NAV) {
      for (const item of group.items) {
        if (item.superuserOnly && !isSuperuser) continue
        if (item.signedInOnly && isGuest) continue
        const keywords = `${item.keywords || ''} ${group.group}`
        const score = scorePaletteItem(query, item.label, keywords)
        if (score >= 0) {
          navItems.push({
            // Path alone is not unique now: Starter pack and
            // Dashboard share /dashboard, Backup and Admin share
            // /admin. Duplicate ids made React reuse rows (#462).
            id: `nav-${item.path}-${item.label}`,
            label: item.label,
            hint: group.group,
            icon: item.icon,
            group: group.group,
            keywords,
            score,
            action: () => { navigate(item.path); close() },
          })
        }
      }
    }

    // Workspaces and quick actions filter by the query too (#456):
    // they used to render under every search, burying the match.
    const wsItems: CmdItem[] = wsWithDemo.flatMap((ws) => {
      const keywords = `workspace ${ws.name}${ws.is_demo ? ' demo read-only' : ''}`
      const score = scorePaletteItem(query, ws.name, keywords)
      if (score < 0) return []
      return [{
        id: `ws-${ws.id}`,
        label: ws.name,
        hint: ws.is_demo ? 'Open demo workspace (read-only)' : 'Open workspace',
        icon: UsersIcon,
        group: 'Workspaces',
        keywords,
        score,
        action: () => { setSelectedWorkspace(ws.id, isGuest ? 'guest' : 'signed-in'); navigate(`/workspaces/${ws.id}`); close() },
      }]
    })

    const quickAll: Omit<CmdItem, 'score'>[] = [
      // Guests see demo only: no workspace creation anywhere.
      ...(!isGuest
        ? [{ id: 'new-ws', label: 'New workspace', hint: 'Create', icon: PlusIcon, group: 'Actions', keywords: 'create workspace new', action: () => { navigate('/workspaces?new=1'); close() } }]
        : []),
      { id: 'invite-teammate', label: 'Invite teammate', hint: 'Invite', icon: UserPlusIcon, group: 'Actions', keywords: 'invite teammate member add team', action: () => { if (selectedWorkspaceId) navigate(`/workspaces/${selectedWorkspaceId}`); else navigate('/workspaces'); close() } },
      { id: 'new-agent', label: 'New agent', hint: 'Create', icon: BotIcon, group: 'Actions', keywords: 'create agent new', action: () => { navigate('/agents'); close() } },
      { id: 'new-workflow', label: 'New workflow', hint: 'Create', icon: WorkflowIcon, group: 'Actions', keywords: 'create workflow new', action: () => { navigate('/workflows'); close() } },
      { id: 'new-prompt', label: 'New prompt', hint: 'Create', icon: FileTextIcon, group: 'Actions', keywords: 'create prompt new', action: () => { navigate('/prompts'); close() } },
      { id: 'add-provider', label: 'Add provider', hint: 'Configure', icon: GlobeIcon, group: 'Actions', keywords: 'add api key provider configure', action: () => { navigate('/providers'); close() } },
      { id: 'shortcuts', label: 'Keyboard shortcuts', hint: 'Press ?', icon: FileTextIcon, group: 'Actions', keywords: 'keyboard shortcuts keys help hotkeys', action: () => { close(); window.dispatchEvent(new Event('agentos:shortcuts')) } },
      { id: 'new-tool', label: 'New tool', hint: 'Create', icon: WrenchIcon, group: 'Actions', keywords: 'create tool new', action: () => { navigate('/tools'); close() } },
    ]
    const quick: CmdItem[] = quickAll.flatMap((item) => {
      const score = scorePaletteItem(query, item.label, item.keywords)
      return score >= 0 ? [{ ...item, score }] : []
    })

    // Ranked by score, stable on the original order for ties, so
    // the highlighted first result is the best match, not the
    // first group that happened to contain a fuzzy hit.
    return [...navItems, ...wsItems, ...quick]
      .map((item, index) => ({ item, index }))
      .sort((a, b) => b.item.score - a.item.score || a.index - b.index)
      .map(({ item }) => item)
  }, [query, wsWithDemo, navigate, setSelectedWorkspace, isSuperuser, selectedWorkspaceId, isGuest])

  // Group for display. With a query the ranked order is the point,
  // so results render as one list; group sections would put a weak
  // Overview match above the exact match in a later group. Empty
  // query keeps the grouped browse layout.
  const groups = useMemo(() => {
    if (query.trim()) {
      return items.length ? [{ group: 'Results', items }] : []
    }
    const order = ['Overview', 'Build', 'Data', 'Test & Ship', 'Settings', 'Workspaces', 'Actions']
    const map = new Map<string, CmdItem[]>()
    for (const item of items) {
      if (!map.has(item.group)) map.set(item.group, [])
      map.get(item.group)!.push(item)
    }
    return order.filter((g) => map.has(g)).map((g) => ({ group: g, items: map.get(g)! }))
  }, [items, query])

  // Flattened for keyboard nav
  const flat = useMemo(() => groups.flatMap((g) => g.items), [groups])

  // Arrow key nav + scroll into view
  useEffect(() => {
    if (active >= flat.length) setActive(flat.length - 1)
  }, [flat.length, active])

  useEffect(() => {
    const el = listRef.current?.querySelector(`[data-idx="${active}"]`)
    el?.scrollIntoView({ block: 'nearest' })
  }, [active])

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(a + 1, flat.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
    else if (e.key === 'Enter') { e.preventDefault(); flat[active]?.action() }
    else if (e.key === 'Escape') close()
  }

  return (
    <AnimatePresence>
      {isOpen && (
        <motion.div
          className="fixed inset-0 z-[90] flex items-start justify-center pt-[16vh] px-4"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15 }}
        >
          {/* Backdrop */}
          <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={close} />

          {/* Panel */}
          <motion.div
            className="relative w-full max-w-lg solid-panel overflow-hidden shadow-2xl"
            initial={{ opacity: 0, scale: 0.97, y: -8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: -8 }}
            transition={{ duration: 0.18, ease: [0.22, 1, 0.36, 1] }}
            role="dialog"
            aria-label="Command palette"
            onMouseMove={(e) => { lastMouseRef.current = { x: e.clientX, y: e.clientY } }}
          >
            {/* Input */}
            <div className="flex items-center gap-3 px-4 py-3.5 border-b border-white/[0.07]">
              <SearchIcon size={17} className="text-surface-500 flex-shrink-0" />
              <input
                ref={inputRef}
                value={query}
                onChange={(e) => { setQuery(e.target.value); setActive(0) }}
                onKeyDown={onKeyDown}
                placeholder="Search pages, workspaces, actions…"
                className="flex-1 bg-transparent outline-none text-sm text-surface-100 placeholder-surface-500"
              />
              <kbd className="hidden sm:inline-flex items-center px-1.5 py-0.5 rounded-md bg-surface-800 border border-surface-700/50 text-[10px] font-mono text-surface-500">
                esc
              </kbd>
            </div>

            {/* Results */}
            <div ref={listRef} className="max-h-[46vh] overflow-y-auto py-2" onMouseDown={(e) => e.preventDefault()}>
              {groups.length === 0 && (
                <div className="px-4 py-10 text-center">
                  <p className="text-sm text-surface-500">No results for “{query}”</p>
                </div>
              )}
              {groups.map((g) => (
                <div key={g.group} className="mb-1">
                  <p className="microlabel px-4 pt-2 pb-1.5">
                    {g.group}
                  </p>
                  {g.items.map((item) => {
                    const flatIdx = flat.indexOf(item)
                    return (
                      <button
                        key={item.id}
                        data-idx={flatIdx}
                        role="option"
                        aria-selected={active === flatIdx}
                        onClick={item.action}
                        // MouseMove, not MouseEnter (#462): a list
                        // re-render under a stationary cursor fires
                        // enter and steals the highlight from the
                        // best match while typing.
                        onMouseMove={(e) => {
                          const last = lastMouseRef.current
                          if (last && last.x === e.clientX && last.y === e.clientY) return
                          setActive(flatIdx)
                        }}
                        className={cn(
                          'w-full flex items-center gap-3 px-4 py-2 text-left transition-colors duration-100',
                          active === flatIdx
                            ? 'bg-primary-500/10 text-surface-100'
                            : 'text-surface-400',
                        )}
                      >
                        <span
                          className={cn(
                            'flex items-center justify-center w-7 h-7 rounded-lg border flex-shrink-0 transition-colors',
                            active === flatIdx
                              ? 'bg-primary-500/15 border-primary-500/30 text-primary-300'
                              : 'bg-surface-800/70 border-surface-700/40 text-surface-500',
                          )}
                        >
                          <item.icon size={14} />
                        </span>
                        <span className="flex-1 min-w-0">
                          <span className="block text-sm font-medium truncate">{item.label}</span>
                          {item.hint && <span className="block text-[11px] text-surface-600 truncate">{item.hint}</span>}
                        </span>
                        <ArrowRightIcon size={13} className="text-surface-600 flex-shrink-0 opacity-0 group-hover:opacity-100" />
                      </button>
                    )
                  })}
                </div>
              ))}
            </div>

            {/* Footer */}
            <div className="flex items-center justify-between px-4 py-2 border-t border-white/[0.07] bg-surface-900/40">
              <div className="flex items-center gap-3 text-[10px] text-surface-600 font-mono">
                <span><kbd className="text-surface-500">↑↓</kbd> navigate</span>
                <span><kbd className="text-surface-500">↵</kbd> open</span>
                <span><kbd className="text-surface-500">esc</kbd> close</span>
              </div>
              <span className="text-[10px] text-surface-600 flex items-center gap-1">
                <LayersIcon size={10} /> {`${flat.length} result${flat.length === 1 ? '' : 's'}`}
              </span>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  )
}

// Convenience: a small "⌘K" button trigger used in the sidebar/topbar.
export function CommandPaletteTrigger() {
  const paletteOpen = useCommandPalette((s) => s.open)
  return (
    <button
      onClick={paletteOpen}
      className="w-full flex items-center gap-3 px-3 py-2 rounded-xl text-sm font-medium transition-all duration-200 text-surface-400 hover:text-surface-200 hover:bg-surface-800/60 border border-surface-700/20 bg-surface-900/40"
    >
      <SearchIcon size={16} />
      <span className="flex-1 text-left">Search…</span>
      <kbd className="px-1.5 py-0.5 rounded-md bg-surface-800 border border-surface-700/50 text-[10px] font-mono text-surface-500">
        ⌘K
      </kbd>
    </button>
  )
}
