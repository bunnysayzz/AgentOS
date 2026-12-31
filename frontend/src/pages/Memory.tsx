import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { LayersIcon, MessageSquareIcon, SearchIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import { fetchMemorySearch, fetchMemorySessionEntries, fetchMemorySessions } from '@/services/graphql'
import { useIsGuest } from '@/utils/guest'
import { apiErrorMessage, apiErrorDetail } from '@/types/api'
import PageHeader from '@/components/PageHeader'
import { Skeleton } from '@/components/Skeleton'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { patchListCachesByPrefix } from '@/api/cachePatch'

interface Entry { id: string; session_id: string; role: string; content: string; memory_type: string; importance?: number; importance_score?: number; pinned?: boolean; review_status?: string; valid_from?: string | null; valid_to?: string | null; superseded_by?: string | null; edited_at?: string | null; agent_id?: string | null; metadata?: { source?: string } | null; created_at: string }

interface SessionSummary { session_id: string; entry_count: number; first_created_at: string | null; last_created_at: string | null; agent_ids: string[]; preview: string | null }

interface AgentRef { id: string; name: string }

// A typed session name is kept exactly as typed, case and
// punctuation included: it becomes the session id, and the list
// shows it back verbatim. Slugifying it turned
// "QA-20261230-memory" into "qa 20261230 memory" (#523). The
// clear-session URL encodes it, so spaces and punctuation are safe.
// Blank means a fresh "manual-..." session, titled by its preview.
function sessionIdFromName(name: string): string {
  const typed = name.trim().slice(0, 128)
  return typed || `manual-${crypto.randomUUID()}`
}

// Machine-made session ids (chat uuids, manual-..., demo and
// workflow sessions) are not names a person typed, so those rows
// title by preview. Anything else is a typed name: show it as-is.
function isMachineSessionId(sessionId: string): boolean {
  return (
    sessionId.startsWith('manual-') ||
    sessionId.startsWith('demo-session-') ||
    sessionId.startsWith('workflow-') ||
    sessionId.startsWith('sess-') ||
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(sessionId)
  )
}

export default function Memory() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Memory" description="Select a workspace to browse memory" wsId={wsId}>
      {(wsId) => <MemoryContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function MemoryContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [sessionId, setSessionId] = useState('')
  const isGuest = useIsGuest()
  const [searchQuery, setSearchQuery] = useState('')
  const [searchTerm, setSearchTerm] = useState('')
  const [newEntry, setNewEntry] = useState('')
  const [newSessionName, setNewSessionName] = useState('')
  const [newSessionContent, setNewSessionContent] = useState('')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingText, setEditingText] = useState('')
  const [supersedingId, setSupersedingId] = useState<string | null>(null)

  const { data: entries, isLoading } = useQuery({
    queryKey: keys.sessionMemory(wsId, sessionId),
    queryFn: () => fetchMemorySessionEntries({ workspaceId: wsId, sessionId }),
    enabled: !!wsId && !!sessionId,
  })

  const { data: searchResults, isLoading: searching } = useQuery({
    queryKey: keys.memorySearch(wsId, searchTerm),
    queryFn: () => fetchMemorySearch({ workspaceId: wsId, query: searchTerm }),
    enabled: !!wsId && !!searchTerm,
  })

  // Session list from the server (Zep-style list endpoint), so users pick
  // a session instead of pasting an ID they were never shown.
  const { data: sessions, isLoading: sessionsLoading } = useQuery({
    queryKey: keys.memorySessions(wsId),
    queryFn: () => fetchMemorySessions({ workspaceId: wsId }),
    enabled: !!wsId,
  })
  const sessionList: SessionSummary[] = Array.isArray(sessions) ? sessions : []

  // Agent names for the session rows (same query key as the Agents page).
  const { data: agentsData } = useQuery({
    queryKey: keys.agents(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/agents/`).then((r) => r.data),
    enabled: !!wsId,
  })
  const agentNames = new Map<string, string>(
    (Array.isArray(agentsData) ? agentsData as AgentRef[] : []).map((a) => [a.id, a.name]),
  )
  const agentLabel = (s: SessionSummary) => {
    const names = s.agent_ids.map((id) => agentNames.get(id) || (agentsData ? 'Deleted agent' : 'Agent')).filter(Boolean)
    return names.length > 0 ? [...new Set(names)].join(', ') : 'No agent'
  }

  const { mutate: clearSession } = useMutation({
    mutationFn: (targetSessionId: string) => api.delete(`/workspaces/${wsId}/memory/sessions/${encodeURIComponent(targetSessionId)}`),
    // Optimistic clear: the entries and the session row leave the
    // caches at once, come back if the delete fails. The invalidate
    // still refetches so the server wins.
    onMutate: async (targetSessionId) => {
      await qc.cancelQueries({ queryKey: keys.sessionMemory(wsId, targetSessionId) })
      await qc.cancelQueries({ queryKey: keys.memorySessions(wsId) })
      const previousEntries = qc.getQueryData<Entry[]>(keys.sessionMemory(wsId, targetSessionId))
      const previousSessions = qc.getQueryData<SessionSummary[]>(keys.memorySessions(wsId))
      qc.setQueryData<Entry[]>(keys.sessionMemory(wsId, targetSessionId), [])
      qc.setQueryData<SessionSummary[]>(keys.memorySessions(wsId), (old) =>
        Array.isArray(old) ? old.filter((s) => s.session_id !== targetSessionId) : old,
      )
      return { previousEntries, previousSessions }
    },
    onError: (_e, targetSessionId, context) => {
      if (context?.previousEntries) qc.setQueryData(keys.sessionMemory(wsId, targetSessionId), context.previousEntries)
      if (context?.previousSessions) qc.setQueryData(keys.memorySessions(wsId), context.previousSessions)
    },
    onSettled: (_data, _err, targetSessionId) => {
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, targetSessionId) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
    },
    onSuccess: (_data, targetSessionId) => {
      if (sessionId === targetSessionId) setSessionId('')
      toast.success('Session deleted', 'Unpinned entries in that session were removed. Pinned entries stay.')
    },
  })

  const { mutate: createEntry, isPending: creatingEntry } = useMutation({
    mutationFn: ({ content, targetSessionId }: { content: string; targetSessionId: string }) => api.post(`/workspaces/${wsId}/memory`, {
      session_id: targetSessionId, role: 'user', content, memory_type: 'conversation'
    }).then((r) => r.data),
    onSuccess: (data, vars) => {
      // The new entry shows at once, not when the refetch lands:
      // same pattern as the workspace create (#218).
      const sid = String(data?.session_id ?? vars.targetSessionId)
      if (data?.id) {
        const row: Entry = {
          id: String(data.id),
          session_id: sid,
          role: String(data.role ?? 'user'),
          content: String(data.content ?? ''),
          memory_type: String(data.memory_type ?? 'conversation'),
          importance_score: typeof data.importance_score === 'number' ? data.importance_score : undefined,
          created_at: typeof data.created_at === 'string' ? data.created_at : new Date().toISOString(),
        }
        qc.setQueryData<Entry[]>(keys.sessionMemory(wsId, sid), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((e) => e.id === row.id) ? list : [...list, row]
        })
      }
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, sid) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      // The entry's session opens at once, so a first entry saved
      // with no sessions around shows up immediately.
      setSessionId(sid)
      setNewEntry('')
      setNewSessionName('')
      setNewSessionContent('')
    },
    onError: (err: unknown) => { const msg = apiErrorMessage(err, 'Failed to save entry'); console.error(msg); },
  })

  const { mutate: deleteEntry } = useMutation({
    mutationFn: (entryId: string) => api.delete(`/memory/${entryId}`),
    // Optimistic delete: the entry leaves the list at once, comes
    // back if the delete fails.
    onMutate: async (entryId) => {
      await qc.cancelQueries({ queryKey: keys.sessionMemory(wsId, sessionId) })
      await qc.cancelQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      await qc.cancelQueries({ queryKey: keys.memorySessions(wsId) })
      const previous = qc.getQueryData<Entry[]>(keys.sessionMemory(wsId, sessionId))
      const previousSessions = qc.getQueryData<SessionSummary[]>(keys.memorySessions(wsId))
      const gone = Array.isArray(previous) ? previous.find((e) => e.id === entryId) : undefined
      qc.setQueryData<Entry[]>(keys.sessionMemory(wsId, sessionId), (old) =>
        Array.isArray(old) ? old.filter((e) => e.id !== entryId) : old,
      )
      // Every cached session list, not just the open one (#532): an
      // entry deleted from search results lingered in its own
      // session cache and reappeared when that session opened.
      patchListCachesByPrefix<Entry>(qc, ['session-memory', wsId], (rows) =>
        rows.filter((e) => e.id !== entryId),
      )
      // Search rows and the session count move at once too (#499):
      // they used to wait on the settled refetch, so a deleted entry
      // stayed searchable and the session still read "1 entries".
      patchListCachesByPrefix<Entry>(qc, keys.memorySearchPrefix(wsId), (rows) =>
        rows.filter((e) => e.id !== entryId),
      )
      const ownerSession = gone?.session_id || sessionId
      qc.setQueryData<SessionSummary[]>(keys.memorySessions(wsId), (old) =>
        Array.isArray(old)
          ? old
              .map((row) =>
                row.session_id === ownerSession
                  ? { ...row, entry_count: Math.max(0, row.entry_count - 1) }
                  : row,
              )
              // A session whose last entry just went is not a
              // session any more (#532): the empty row lingered
              // until the refetch.
              .filter((row) => row.session_id !== ownerSession || row.entry_count > 0)
          : old,
      )
      return { previous, previousSessions }
    },
    onError: (err: unknown, _vars, context) => {
      if (context?.previous) qc.setQueryData(keys.sessionMemory(wsId, sessionId), context.previous)
      if (context?.previousSessions) qc.setQueryData(keys.memorySessions(wsId), context.previousSessions)
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      toast.error('Delete failed', apiErrorDetail(err))
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, sessionId) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
    },
    onSuccess: () => {
      toast.success('Entry deleted', 'Memory entry removed.')
    },
  })

  const { mutate: updateEntry } = useMutation({
    mutationFn: ({ entryId, changes }: { entryId: string; changes: { content?: string; pinned?: boolean; review_status?: string } }) =>
      api.patch(`/memory/${entryId}`, changes).then((r) => r.data),
    onSuccess: (_data, vars) => {
      // Show the edit at once in the list and every cached search
      // (#499), and refresh session summaries: this mutation never
      // invalidated them, so preview/count stayed stale for good.
      const patch = (rows: Entry[]) =>
        rows.map((e) => (e.id === vars.entryId ? { ...e, ...vars.changes } : e))
      qc.setQueryData<Entry[]>(keys.sessionMemory(wsId, sessionId), (old) =>
        Array.isArray(old) ? patch(old) : old,
      )
      patchListCachesByPrefix<Entry>(qc, keys.memorySearchPrefix(wsId), patch)
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, sessionId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      setEditingId(null)
      toast.success(vars.changes.review_status ? `Entry ${vars.changes.review_status}` : vars.changes.pinned !== undefined ? (vars.changes.pinned ? 'Entry pinned' : 'Entry unpinned') : 'Entry updated',
        vars.changes.review_status === 'approved' ? 'Agents can recall this entry now.' : vars.changes.review_status === 'rejected' ? 'Search will never return this entry.' : vars.changes.pinned ? 'Pinned entries survive compression and session clear.' : 'Memory entry saved.')
    },
    onError: (err: unknown) => toast.error('Update failed', apiErrorDetail(err)),
  })

  const { mutate: supersedeEntry } = useMutation({
    mutationFn: ({ entryId, content }: { entryId: string; content: string }) =>
      api.post(`/workspaces/${wsId}/memory/${entryId}/supersede`, { content }).then((r) => r.data),
    onSuccess: (_data, vars) => {
      const patch = (rows: Entry[]) =>
        rows.map((e) => (e.id === vars.entryId ? { ...e, content: vars.content } : e))
      qc.setQueryData<Entry[]>(keys.sessionMemory(wsId, sessionId), (old) =>
        Array.isArray(old) ? patch(old) : old,
      )
      patchListCachesByPrefix<Entry>(qc, keys.memorySearchPrefix(wsId), patch)
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, sessionId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      setEditingId(null)
      setSupersedingId(null)
      toast.success('Fact updated', 'The old version stays as history. Search now returns the new one.')
    },
    onError: (err: unknown) => toast.error('Supersede failed', apiErrorDetail(err)),
  })

  const { mutate: consolidate, isPending: consolidating } = useMutation({
    mutationFn: () => api.post(`/workspaces/${wsId}/memory/consolidate`, null, { params: { session_id: sessionId, max_entries: 50 } }).then((r) => r.data),
    onSuccess: (data: { consolidated?: number; summarized?: boolean }) => {
      qc.invalidateQueries({ queryKey: keys.sessionMemory(wsId, sessionId) })
      qc.invalidateQueries({ queryKey: keys.memorySearchPrefix(wsId) })
      qc.invalidateQueries({ queryKey: keys.memorySessions(wsId) })
      const n = data?.consolidated ?? 0
      if (n === 0) {
        toast.success('Memory consolidated', 'Nothing past the limit, no entries removed.')
      } else if (data?.summarized) {
        toast.success('Memory consolidated', `${n} old entries summarised into one summary entry, then removed.`)
      } else {
        toast.success('Memory consolidated', `${n} old entries removed. No provider was available to summarise them, so they were pruned only.`)
      }
    },
  })

  const entryList: Entry[] = Array.isArray(entries) ? entries : []
  const searchList: Entry[] = Array.isArray(searchResults) ? searchResults : []


  return (
    <div className="space-y-6">
      <PageHeader
        title="Memory"
        subtitle="Conversation & session memory"
        workspacePicker
        actions={(
          <span className="inline-flex items-center gap-2">
            {isGuest && (
              <Link to="/login?next=/memory&reason=Saving+memory+needs+an+account" className="btn-primary inline-flex items-center gap-2 text-sm" title="Saving memory needs an account">Sign in to create</Link>
            )}
            <Link to="/knowledge" className="btn-secondary inline-flex items-center gap-2 text-sm"><LayersIcon size={14} />Knowledge</Link>
          </span>
        )}
      />
      {isGuest && (
        <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
          Read-only demo memory. Search and browsing work here.{' '}
          <Link to="/login?next=/memory&reason=Saving+memory+needs+an+account" className="text-primary-400 hover:underline">Sign in to create</Link>{' '}
          your own entries.
        </p>
      )}

      {/* SearchIcon */}
      <div className="glass-panel p-5">
        <h3 className="font-medium mb-3 flex items-center gap-2"><SearchIcon size={16} /> Search Memory</h3>
        <div className="flex gap-2">
          <input type="text" placeholder="Search keywords..." value={searchQuery} onChange={(e) => setSearchQuery(e.target.value)} className="input-field flex-1"
            onKeyDown={(e) => { if (e.key === 'Enter' && searchQuery.trim()) setSearchTerm(searchQuery.trim()) }} />
          <button onClick={() => { if (searchQuery.trim()) setSearchTerm(searchQuery.trim()) }} className="btn-primary">Search</button>
        </div>
        {searching && <div className="text-sm text-surface-500 mt-2">Searching...</div>}
        {searchTerm && searchList.length > 0 && (
          <div className="mt-4 space-y-2 max-h-60 overflow-y-auto">
            {searchList.map((e) => (
              <div key={e.id} className="py-2 px-3 rounded-xl bg-surface-800/50">
                <div className="flex items-center gap-2 mb-1"><span className={cn('chip text-[10px]', e.role === 'assistant' ? 'text-emerald-400' : 'text-primary-400')}>{e.role}</span><span className="text-[10px] text-surface-500">{e.memory_type}</span></div>
                <p className="text-sm text-surface-300 line-clamp-2">{e.content}</p>
              </div>
            ))}
          </div>
        )}
        {searchTerm && searchList.length === 0 && !searching && <p className="text-sm text-surface-500 mt-2">No results for "{searchTerm}"</p>}
      </div>

      {/* Session browser */}
      <div className="glass-panel p-5">
        <div className="flex items-center justify-between mb-3">
          <h3 className="font-medium flex items-center gap-2"><MessageSquareIcon size={16} /> Session Memory</h3>
          {sessionId && (
            <div className="flex gap-2">
              {!isGuest && (
              <button onClick={() => consolidate()} disabled={consolidating} className="btn-secondary flex items-center gap-1 text-xs">
                {consolidating ? <div className="w-3 h-3 border-2 border-surface-400/30 border-t-surface-400 rounded-full animate-spin" /> : <LayersIcon size={14} />}
                Compress old entries (keeps the last 50, summarises the rest)
              </button>
              )}
              {!isGuest && <button onClick={() => confirm.danger('Clear Session?','This will permanently delete all unpinned memory entries for this session. Pinned entries stay.',async () => clearSession(sessionId))} className="btn-secondary flex items-center gap-1 text-red-400 hover:text-red-300"><Trash2Icon size={14} />Clear</button>}
            </div>
          )}
        </div>

        {/* Manual entry: the only way to start a session without an
            agent chat. With no sessions at all this is the only way
            to get a first entry in. */}
        {!isGuest && (
          <div className="mb-4 rounded-xl border border-surface-700/30 bg-surface-800/50 p-4">
            <h4 className="text-sm font-medium mb-3">New memory entry</h4>
            <div className="flex flex-col gap-2">
              <input type="text" placeholder="Session name (optional, e.g. Launch notes)" value={newSessionName} onChange={(e) => setNewSessionName(e.target.value)} className="input-field" />
              <div className="flex gap-2">
                <input type="text" placeholder="Write something to remember..." value={newSessionContent} onChange={(e) => setNewSessionContent(e.target.value)} className="input-field flex-1"
                  onKeyDown={(e) => { if (e.key === 'Enter' && newSessionContent.trim()) createEntry({ content: newSessionContent.trim(), targetSessionId: sessionIdFromName(newSessionName) }) }} />
                <button onClick={() => { if (newSessionContent.trim()) createEntry({ content: newSessionContent.trim(), targetSessionId: sessionIdFromName(newSessionName) }) }} disabled={creatingEntry || !newSessionContent.trim()} className="btn-primary flex items-center gap-1 text-xs">
                  {creatingEntry ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <MessageSquareIcon size={14} />}
                  Save entry
                </button>
              </div>
            </div>
          </div>
        )}

        {sessionsLoading ? (
          <div className="space-y-2">{[1, 2, 3].map((i) => <Skeleton key={i} className="h-14 rounded-xl" />)}</div>
        ) : sessionList.length === 0 ? (
          <div className="py-4" data-testid="memory-empty-guidance">
            <p className="text-sm text-surface-300 text-center">No memory yet. Memory is what your agents remember between chats.</p>
            <ol className="mt-3 space-y-1.5 text-sm text-surface-400 list-decimal list-inside max-w-xl mx-auto">
              {isGuest ? (
                <li>Sign in to save your own entries, for example a fact or preference an agent should keep.</li>
              ) : (
                <li>Save a first entry above, for example a fact or preference an agent should keep.</li>
              )}
              <li>Or run an agent in the <Link to="/playground" className="text-primary-400 hover:text-primary-300">Playground</Link>; the chat becomes a session here.</li>
              <li>Pin entries that must survive compression. Pending entries need your review before agents can recall them.</li>
            </ol>
          </div>
        ) : (
          <div className="space-y-2 mb-4">
            {sessionList.map((s) => (
              <div
                key={s.session_id}
                role="button"
                tabIndex={0}
                onClick={() => setSessionId(s.session_id)}
                onKeyDown={(e) => { if (e.key === 'Enter') setSessionId(s.session_id) }}
                className={cn(
                  'w-full text-left py-3 px-4 rounded-xl border cursor-pointer transition-all',
                  sessionId === s.session_id
                    ? 'bg-primary-500/10 border-primary-500/30'
                    : 'bg-surface-800/50 border-surface-700/30 hover:border-surface-600',
                )}
              >
                <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-sm text-surface-200 truncate">
                    {!isMachineSessionId(s.session_id)
                      ? s.session_id
                      : s.preview || 'Untitled session'}
                  </p>
                  {s.preview && !isMachineSessionId(s.session_id) && (
                    <p className="text-xs text-surface-500 truncate mt-0.5">{s.preview}</p>
                  )}
                  <p className="text-[11px] text-surface-500 mt-1">
                    {agentLabel(s)} · {s.entry_count} {s.entry_count === 1 ? 'entry' : 'entries'}
                    {s.first_created_at && ` · started ${new Date(s.first_created_at).toLocaleString()}`}
                  </p>
                </div>
                {!isGuest && (
                  <button
                    type="button"
                    aria-label={`Delete session ${s.preview || s.session_id}`}
                    title="Delete this session"
                    onClick={(e) => {
                      e.stopPropagation()
                      confirm.danger('Delete session?', 'This permanently deletes all unpinned memory entries in this session. Pinned entries stay.', async () => clearSession(s.session_id), 'Delete session')
                    }}
                    className="p-1.5 rounded-lg text-surface-500 hover:text-red-400 hover:bg-red-500/10 transition-all shrink-0"
                  >
                    <Trash2Icon size={14} />
                  </button>
                )}
                </div>
              </div>
            ))}
          </div>
        )}

        {sessionId && !isGuest && (
          <div className="flex gap-2 mb-4">
            <input type="text" placeholder="Type a message to add to memory..." value={newEntry} onChange={(e) => setNewEntry(e.target.value)} className="input-field flex-1"
              onKeyDown={(e) => { if (e.key === 'Enter' && newEntry.trim() && sessionId) createEntry({ content: newEntry.trim(), targetSessionId: sessionId }) }} />
            <button onClick={() => { if (newEntry.trim() && sessionId) createEntry({ content: newEntry.trim(), targetSessionId: sessionId }) }} disabled={creatingEntry || !newEntry.trim()} className="btn-primary flex items-center gap-1 text-xs">
              {creatingEntry ? <div className="w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <MessageSquareIcon size={14} />}
              Add
            </button>
          </div>
        )}
        {isLoading ? (
          <div className="space-y-2">{[1, 2, 3, 4, 5].map((i) => <Skeleton key={i} className="h-12 rounded-xl" />)}</div>
        ) : sessionId && entryList.length === 0 ? (
          <div className="py-4 text-center">
            <p className="text-sm text-surface-400">No memory entries for this session yet.</p>
            <p className="text-xs text-surface-500 mt-1">
              Entries appear here after an agent chat stores memory. Add one above,
              or run an agent in the{' '}
              <Link to="/playground" className="text-primary-400 hover:text-primary-300">Playground</Link>{' '}
              to start a session.
            </p>
          </div>
        ) : (
          <div className="space-y-2 max-h-[500px] overflow-y-auto">
            {entryList.map((e) => (
              <div key={e.id} className={cn('group relative py-3 px-4 pr-9 rounded-xl', e.role === 'assistant' ? 'bg-primary-500/5 border border-primary-500/10' : 'bg-surface-800/50')}>
                <div className="flex items-center gap-2 mb-1 pr-4">
                  <span className={cn('chip text-[10px]', e.role === 'assistant' ? 'text-emerald-400 bg-emerald-500/10' : 'text-primary-400 bg-primary-500/10')}>{e.role}</span>
                  <span className="text-[10px] text-surface-500">{e.memory_type}</span>
                  {e.pinned && <span className="chip text-[10px] text-amber-400 bg-amber-500/10">pinned</span>}
                  {e.review_status === 'pending' && <span className="chip text-[10px] text-amber-400 bg-amber-500/10">pending review</span>}
                  {e.review_status === 'rejected' && <span className="chip text-[10px] text-red-400 bg-red-500/10">rejected</span>}
                  {e.valid_to && <span className="chip text-[10px] text-surface-400 bg-surface-500/10">superseded {new Date(e.valid_to).toLocaleDateString()}</span>}
                </div>
                <p className="text-[11px] text-surface-500 mb-1">
                  {e.metadata?.source ? `Source: ${e.metadata.source} · ` : ''}{e.agent_id ? `Agent ${String(e.agent_id).slice(0, 8)} · ` : ''}{new Date(e.created_at).toLocaleString()}{e.edited_at ? ' · edited by you' : ''}
                </p>
                {editingId === e.id ? (
                  <div className="flex gap-2">
                    <input type="text" value={editingText} onChange={(ev) => setEditingText(ev.target.value)} className="input-field flex-1" aria-label="Edit memory entry" />
                    <button onClick={() => editingText.trim() && (supersedingId === e.id ? supersedeEntry({ entryId: e.id, content: editingText.trim() }) : updateEntry({ entryId: e.id, changes: { content: editingText.trim() } }))} className="btn-primary text-xs">{supersedingId === e.id ? 'Save as new fact' : 'Save'}</button>
                    <button onClick={() => { setEditingId(null); setSupersedingId(null) }} className="btn-secondary text-xs">Cancel</button>
                  </div>
                ) : (
                  <p className="text-sm text-surface-300 whitespace-pre-wrap">{e.content}</p>
                )}
                {!isGuest && editingId !== e.id && (
                  <div className="flex gap-2 mt-2">
                    <button onClick={() => updateEntry({ entryId: e.id, changes: { pinned: !e.pinned } })} className="btn-secondary text-[11px] px-2 py-1">
                      {e.pinned ? 'Unpin' : 'Pin'}
                    </button>
                    <button onClick={() => { setEditingId(e.id); setEditingText(e.content); setSupersedingId(null) }} className="btn-secondary text-[11px] px-2 py-1">Edit</button>
                    {!e.valid_to && !e.pinned && (
                      <button onClick={() => { setEditingId(e.id); setEditingText(e.content); setSupersedingId(e.id) }} className="btn-secondary text-[11px] px-2 py-1" title="Replace this fact, keep the old one as history">Supersede</button>
                    )}
                    {e.review_status === 'pending' && (
                      <>
                        <button onClick={() => updateEntry({ entryId: e.id, changes: { review_status: 'approved' } })} className="btn-primary text-[11px] px-2 py-1">Approve</button>
                        <button onClick={() => updateEntry({ entryId: e.id, changes: { review_status: 'rejected' } })} className="btn-secondary text-[11px] px-2 py-1">Reject</button>
                      </>
                    )}
                  </div>
                )}
                {!isGuest && (
                <button
                  onClick={() => confirm.danger('Delete Entry?', 'This memory entry will be permanently removed.', async () => deleteEntry(e.id))}
                  className="absolute top-2.5 right-2 p-1.5 rounded-lg text-surface-600 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-red-400 hover:bg-red-500/10 transition-all"
                  title="Delete entry"
                  aria-label={`Delete entry from ${e.role}`}
                >
                  <Trash2Icon size={13} />
                </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}

