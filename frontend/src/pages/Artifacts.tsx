import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { ArchiveIcon, ArrowLeftIcon, ChevronRightIcon, CodeIcon, FileIcon, ImageIcon, PlusIcon } from '@/components/Icons'
import api from '@/services/api'
import { useIsGuest } from '@/utils/guest'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { cn } from '@/utils/cn'

interface Artifact { id: string; name: string; content_type: string; size_bytes: number; version: number; checksum?: string; created_at: string }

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
  const [detailId, setDetailId] = useState<string | null>(null)
  const [form, setForm] = useState({ name: '', content_type: 'application/octet-stream', metadata: '' })
  const [filterType, setFilterType] = useState('')

  const { data: artifacts, isLoading } = useQuery({
    queryKey: ['artifacts', wsId, filterType],
    queryFn: () => api.get(`/workspaces/${wsId}/artifacts/`, { params: { content_type: filterType || undefined } }).then((r) => r.data),
    enabled: !!wsId,
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post(`/workspaces/${wsId}/artifacts/`, { name: d.name, content_type: d.content_type, metadata: d.metadata ? JSON.parse(d.metadata) : undefined }).then((r) => r.data),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['artifacts', wsId] }); qc.invalidateQueries({ queryKey: ['dashboard-stats'] }); setShowCreate(false); setForm({ name: '', content_type: 'application/octet-stream', metadata: '' }) },
  })

  const list: Artifact[] = Array.isArray(artifacts) ? artifacts : []


  if (detailId) {
    const a = list.find((x) => x.id === detailId)
    if (!a) return <div className="space-y-4"><button onClick={() => setDetailId(null)} className="text-primary-400">&larr; Back</button><p>Not found</p></div>
    return (
      <div className="space-y-6">
        <button onClick={() => setDetailId(null)} className="inline-flex items-center gap-1.5 text-sm text-surface-400 hover:text-surface-200"><ArrowLeftIcon size={14} />Back</button>
        <div className="flex items-start justify-between">
          <div><h1 className="text-2xl font-bold">{a.name}</h1><p className="text-surface-400 text-sm mt-1">{a.content_type}</p></div>
          <span className="chip">v{a.version}</span>
        </div>
        <div className="grid grid-cols-3 gap-4">
          <div className="card"><p className="text-xs text-surface-500 mb-1">Size</p><p className="font-medium">{a.size_bytes > 1024 ? `${(a.size_bytes / 1024).toFixed(1)} KB` : `${a.size_bytes} B`}</p></div>
          <div className="card"><p className="text-xs text-surface-500 mb-1">Version</p><p className="font-medium">{a.version}</p></div>
          <div className="card"><p className="text-xs text-surface-500 mb-1">Checksum</p><p className="font-mono text-xs truncate">{a.checksum || '-'}</p></div>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Artifacts"
        subtitle={`${list.length} artifact${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={isGuest ? (<Link to="/login?next=/artifacts&reason=Creating+artifacts+needs+an+account" className="btn-primary flex items-center gap-2" title="Creating artifacts needs an account"><PlusIcon size={16} />New Artifact</Link>) : (<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Artifact</button>)}
      />

      <div className="flex gap-2 items-center">
        {['', 'image/', 'application/json', 'text/'].map((ct) => (
          <button key={ct} onClick={() => setFilterType(ct)} className={cn('chip cursor-pointer hover:bg-surface-700 transition-colors', filterType === ct && 'bg-primary-500/20 text-primary-400 border-primary-500/30')}>
            {ct || 'All'}
          </button>
        ))}
      </div>

      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : list.length === 0 ? (
        <EmptyState
          icon={<ArchiveIcon size={24} />}
          title="No artifacts yet"
          description="Register your first artifact to track files produced by agents"
          action={<button onClick={() => setShowCreate(true)} className="btn-primary">New Artifact</button>}
        />
      ) : (
        <div className="grid gap-3">{list.map((a) => (
          <div key={a.id} onClick={() => setDetailId(a.id)} className="card flex items-center justify-between group cursor-pointer">
            <div className="flex items-center gap-4">
              <div className="w-10 h-10 rounded-xl bg-surface-800 border border-surface-700/50 flex items-center justify-center">{contentTypeIcon(a.content_type)}</div>
              <div><p className="font-medium group-hover:text-primary-400 transition-colors">{a.name}</p><p className="text-xs text-surface-500">{a.content_type} · v{a.version} · {a.size_bytes > 1024 ? `${(a.size_bytes / 1024).toFixed(1)} KB` : `${a.size_bytes} B`}</p></div>
            </div>
            <ChevronRightIcon size={16} className="text-surface-500 opacity-0 group-hover:opacity-100 transition-opacity" />
          </div>
        ))}</div>
      )}
      {showCreate && !isGuest && (
        <CreateModal
          title="Register Artifact"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary flex-1">Cancel</button>
              <button onClick={() => create(form)} disabled={!form.name.trim() || creating} className="btn-primary flex-1 flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Create</>}
              </button>
            </>
          }
        >
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="my-file.json" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Content Type</label><select value={form.content_type} onChange={(e) => setForm({ ...form, content_type: e.target.value })} className="input-field"><option value="application/octet-stream">Binary</option><option value="application/json">JSON</option><option value="text/plain">Text</option><option value="image/png">PNG Image</option><option value="text/yaml">YAML</option></select></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Metadata (JSON)</label><textarea placeholder='{"key": "value"}' value={form.metadata} onChange={(e) => setForm({ ...form, metadata: e.target.value })} className="input-field min-h-[60px] resize-none font-mono text-sm" rows={2} /></div>
        </CreateModal>
      )}
    </div>
  )
}
