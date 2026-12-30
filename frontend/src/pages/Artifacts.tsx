import { formatDate } from '@/utils/datetime'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { keepPreviousData, useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ArchiveIcon, ArrowLeftIcon, ChevronRightIcon, CodeIcon, DownloadIcon, FileIcon, ImageIcon, PlusIcon, SearchIcon } from '@/components/Icons'
import Markdown from 'react-markdown'
import api from '@/services/api'
import { useIsGuest } from '@/utils/guest'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { cn } from '@/utils/cn'

import { downloadStoredArtifact } from '@/services/storage'
import { keys } from '@/api/keys'

interface Artifact { id: string; name: string; content_type: string; size_bytes: number; version: number; checksum?: string; created_at: string; artifact_metadata?: Record<string, unknown> | null; storage_backend?: string | null; has_stored_bytes?: boolean }

/** Artifacts with stored bytes download through the API (S3-backed ones
 * redirect to a short-lived presigned URL; local files stream). Older
 * artifacts keep the metadata-content fallback: the text content saved
 * in metadata at create time, falling back to the metadata JSON itself.
 * Binary artifacts with neither have nothing to show. */
export function artifactContent(a: Artifact): string | null {
  const meta = a.artifact_metadata
  if (meta && typeof meta.content === 'string' && meta.content) return meta.content
  if (meta && Object.keys(meta).length > 0) return JSON.stringify(meta, null, 2)
  return null
}

export function downloadArtifact(a: Artifact, workspaceId?: string) {
  if (a.has_stored_bytes && workspaceId) {
    void downloadStoredArtifact(workspaceId, a.id, a.name)
    return
  }
  const content = artifactContent(a)
  if (content === null) return
  const blob = new Blob([content], { type: a.content_type || 'text/plain' })
  const url = URL.createObjectURL(blob)
  const el = document.createElement('a')
  el.href = url
  el.download = a.name
  el.click()
  URL.revokeObjectURL(url)
}

function contentTypeIcon(ct: string) {
  if (ct.startsWith('image')) return <ImageIcon size={18} />
  if (ct.includes('json') || ct.includes('yaml')) return <CodeIcon size={18} />
  return <FileIcon size={18} />
}

export default function Artifacts() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Artifacts" description="Select a workspace to view artifacts" wsId={wsId}>
      {(wsId) => <ArtifactsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function ArtifactsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const isGuest = useIsGuest()
  const { canWrite } = useWorkspaceRole(wsId)
  const [detailId, setDetailId] = useState<string | null>(null)
  const [form, setForm] = useState({ name: '', content_type: 'application/octet-stream', metadata: '', content: '' })
  const [filterType, setFilterType] = useState('')
  const [search, setSearch] = useState('')

  const { data: artifacts, isLoading } = useQuery({
    queryKey: keys.artifacts(wsId),
    // The API filters by exact content type, so a prefix like text/
    // returned nothing. Fetch the list and filter by prefix here.
    queryFn: () => api.get(`/workspaces/${wsId}/artifacts/`).then((r) => r.data),
    enabled: !!wsId,
    // Filter change keeps the previous list on screen while the new
    // one loads, instead of dropping back to skeletons.
    placeholderData: keepPreviousData,
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => {
      let metadata: Record<string, unknown> | undefined
      if (d.metadata) {
        try {
          metadata = JSON.parse(d.metadata)
        } catch {
          throw new Error('Metadata is not valid JSON.')
        }
      }
      if (d.content) metadata = { ...(metadata || {}), content: d.content }
      return api.post(`/workspaces/${wsId}/artifacts/`, { name: d.name, content_type: d.content_type, metadata }).then((r) => r.data)
    },
    onSuccess: (data) => {
      // The new row lands in the list cache at once, not when the
      // refetch happens to land: same pattern as the workspace create
      // (#218). Only when it matches the active type filter, so a
      // filtered list never shows a row that does not belong. The
      // invalidate below still refetches so the server stays the
      // source of truth.
      if (data?.id && (!filterType || data.content_type === filterType)) {
        qc.setQueryData<Artifact[]>(keys.artifacts(wsId, filterType), (old) => {
          const list = Array.isArray(old) ? old : []
          return list.some((a) => a.id === data.id) ? list : [...list, data]
        })
      }
      qc.invalidateQueries({ queryKey: keys.artifacts(wsId) }); qc.invalidateQueries({ queryKey: keys.dashboardStats() }); setShowCreate(false); setForm({ name: '', content_type: 'application/octet-stream', metadata: '', content: '' })
    },
  })

  const { mutate: uploadFile } = useMutation({
    mutationFn: (file: File) => {
      const fd = new FormData()
      fd.append('file', file)
      return api.post(`/workspaces/${wsId}/artifacts/${detailId}/upload`, fd, { headers: { 'Content-Type': 'multipart/form-data' } }).then((r) => r.data)
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: keys.artifacts(wsId) }) },
  })

  const allArtifacts: Artifact[] = Array.isArray(artifacts) ? artifacts : []
  const list = allArtifacts.filter((a) => {
    if (filterType && !a.content_type.startsWith(filterType)) return false
    const term = search.trim().toLowerCase()
    return !term || `${a.name} ${a.content_type}`.toLowerCase().includes(term)
  })


  if (detailId) {
    const a = allArtifacts.find((x) => x.id === detailId)
    if (!a) return <div className="space-y-4"><button onClick={() => setDetailId(null)} className="text-primary-400">&larr; Back</button><p>Not found</p></div>
    const content = artifactContent(a)
    const isJson = a.content_type.includes('json') || (content !== null && (() => { try { JSON.parse(content); return true } catch { return false } })())
    const isMarkdown = a.content_type.includes('markdown')
    return (
      <div className="space-y-6">
        <button onClick={() => setDetailId(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200"><ArrowLeftIcon size={14} />Back</button>
        <div className="flex items-start justify-between gap-3 flex-wrap">
          <div><h1 className="text-2xl font-bold">{a.name}</h1><p className="text-surface-400 text-sm mt-1">{a.content_type}</p></div>
          <div className="flex items-center gap-2">
            <span className="chip">v{a.version}</span>
            <button onClick={() => downloadArtifact(a, wsId)} disabled={content === null && !a.has_stored_bytes} className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3 disabled:opacity-40" title={content === null && !a.has_stored_bytes ? 'No stored content to download' : 'Download content as a file'}>
              <DownloadIcon size={14} />Download
            </button>
            {canWrite && (
              <label className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3 cursor-pointer" title="Upload file bytes for this artifact (new version)">
                <PlusIcon size={14} />Upload file
                <input
                  type="file"
                  className="hidden"
                  onChange={(e) => {
                    const file = e.target.files?.[0]
                    if (file) uploadFile(file)
                    e.target.value = ''
                  }}
                />
              </label>
            )}
          </div>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          <div className="card"><p className="text-xs text-surface-500 mb-1">Size</p><p className="font-medium">{a.size_bytes > 1024 ? `${(a.size_bytes / 1024).toFixed(1)} KB` : `${a.size_bytes} B`}</p></div>
          <div className="card"><p className="text-xs text-surface-500 mb-1">Version</p><p className="font-medium">{a.version}</p></div>
          <div className="card"><p className="text-xs text-surface-500 mb-1">Checksum</p><p className="font-mono text-xs truncate">{a.checksum || '-'}</p></div>
        </div>
        <div className="glass-panel p-5">
          <h3 className="font-medium mb-3">Preview</h3>
          {content === null ? (
            <p className="text-sm text-surface-500">No stored content to preview. This artifact was registered without content, only metadata.</p>
          ) : isMarkdown ? (
            <div className="prose prose-invert prose-sm max-w-none"><Markdown>{content}</Markdown></div>
          ) : isJson ? (
            <pre className="text-sm font-mono text-surface-300 whitespace-pre-wrap break-words overflow-auto max-h-[480px]">{JSON.stringify(JSON.parse(content), null, 2)}</pre>
          ) : (
            <pre className="text-sm text-surface-300 whitespace-pre-wrap break-words overflow-auto max-h-[480px]">{content}</pre>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Artifacts"
        subtitle={isLoading ? 'Loading artifacts…' : `${list.length} artifact${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={isGuest ? (<Link to="/login?next=/artifacts&reason=Creating+artifacts+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating artifacts needs an account"><PlusIcon size={16} />Sign in to create</Link>) : canWrite ? (<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Artifact</button>) : undefined}
      />

      <div className="flex flex-wrap gap-2 items-center">
        {([['', 'All'], ['image/', 'Images'], ['application/json', 'JSON'], ['text/', 'Text']] as const).map(([ct, label]) => (
          <button key={ct || 'all'} onClick={() => setFilterType(ct)} className={cn('chip cursor-pointer hover:bg-surface-700 transition-colors', filterType === ct && 'bg-primary-500/20 text-primary-400 border-primary-500/30')}>
            {label}
          </button>
        ))}
        <div className="relative flex-1 min-w-[180px] max-w-sm">
          <SearchIcon size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-surface-500" />
          <input type="text" placeholder="Search artifacts..." value={search} onChange={(e) => setSearch(e.target.value)} className="input-field pl-9 py-1.5 text-sm" aria-label="Search artifacts" />
        </div>
      </div>

      {isLoading ? (
        <div className="grid gap-3" data-testid="artifacts-loading" aria-busy="true" aria-label="Loading artifacts">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : list.length === 0 ? (
        <EmptyState
          icon={<ArchiveIcon size={24} />}
          title={allArtifacts.length === 0 ? 'No artifacts yet' : 'No matching artifacts'}
          description={allArtifacts.length === 0 ? 'Register your first artifact to track files produced by agents' : 'Nothing matches that filter or search.'}
          action={allArtifacts.length > 0 ? <button onClick={() => { setFilterType(''); setSearch('') }} className="btn-primary">Clear filter</button> : isGuest ? <Link to="/login?next=/artifacts&reason=Creating+artifacts+needs+an+account" className="btn-primary">Sign in to create</Link> : canWrite ? <button onClick={() => setShowCreate(true)} className="btn-primary">New Artifact</button> : undefined}
        />
      ) : (
        <div className="grid gap-3">{list.map((a) => (
          <div key={a.id} onClick={() => setDetailId(a.id)} className="card flex items-center justify-between group cursor-pointer">
            <div className="flex items-center gap-4">
              <div className="w-10 h-10 rounded-xl bg-surface-800 border border-surface-700/50 flex items-center justify-center">{contentTypeIcon(a.content_type)}</div>
              <div><p className="font-medium group-hover:text-primary-400 transition-colors">{a.name}{list.filter((x) => x.name === a.name).length > 1 && <span className="chip ml-2 text-[10px]" title="Another artifact has this name. The id and date below tell them apart.">duplicate name</span>}</p><p className="text-xs text-surface-500">{a.content_type} · v{a.version} · {a.size_bytes > 1024 ? `${(a.size_bytes / 1024).toFixed(1)} KB` : `${a.size_bytes} B`} · {formatDate(a.created_at)} · id {a.id.slice(0, 8)}</p></div>
            </div>
            <div className="flex items-center gap-1 flex-shrink-0">
              <button
                onClick={(e) => { e.stopPropagation(); downloadArtifact(a, wsId) }}
                disabled={artifactContent(a) === null && !a.has_stored_bytes}
                className="p-1.5 rounded-lg text-surface-500 hover:text-primary-400 hover:bg-primary-500/10 transition-all disabled:opacity-30"
                title={artifactContent(a) === null && !a.has_stored_bytes ? 'No stored content to download' : 'Download content'}
              >
                <DownloadIcon size={14} />
              </button>
              <ChevronRightIcon size={16} className="text-surface-500 opacity-0 group-hover:opacity-100 transition-opacity" />
            </div>
          </div>
        ))}</div>
      )}
      {showCreate && !isGuest && canWrite && (
        <CreateModal
          title="Register Artifact"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary">Cancel</button>
              <button onClick={() => create(form)} disabled={!form.name.trim() || creating} className="btn-primary flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Create</>}
              </button>
            </>
          }
        >
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="my-file.json" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Content Type</label><select value={form.content_type} onChange={(e) => setForm({ ...form, content_type: e.target.value })} className="input-field"><option value="application/octet-stream">Binary</option><option value="application/json">JSON</option><option value="text/plain">Text</option><option value="text/markdown">Markdown</option><option value="image/png">PNG Image</option><option value="text/yaml">YAML</option></select></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Content (optional)</label><textarea placeholder="Paste the artifact content here to preview and download it later" value={form.content} onChange={(e) => setForm({ ...form, content: e.target.value })} className="input-field min-h-[80px] resize-none font-mono text-sm" rows={3} /><p className="text-xs text-surface-500 mt-1.5">Stored with the artifact metadata and as bytes in the configured object storage (local disk by default, any S3-compatible bucket when the operator picked one).</p></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Metadata (JSON)</label><textarea placeholder='{"key": "value"}' value={form.metadata} onChange={(e) => setForm({ ...form, metadata: e.target.value })} className="input-field min-h-[60px] resize-none font-mono text-sm" rows={2} /></div>
        </CreateModal>
      )}
    </div>
  )
}
