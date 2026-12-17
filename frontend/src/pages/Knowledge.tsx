import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { BrainIcon, FileTextIcon, LayersIcon, SearchIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import { apiErrorMessage } from '@/types/api'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { useWorkspaceRole } from '@/hooks/useWorkspaceRole'
import { useIsGuest } from '@/utils/guest'
import { confirm } from '@/stores/confirmStore'
import { toast } from '@/stores/toastStore'
import { keys } from '@/api/keys'

interface Chunk {
  index: number
  text: string
  char_start: number
  char_end: number
  heading?: string | null
}

interface Preview {
  name: string
  char_count: number
  chunk_count: number
  chunks: Chunk[]
  chunks_truncated: boolean
  warnings: string[]
}

interface Doc {
  id: string
  name: string
  char_count: number
  chunk_count: number
  created_at?: string
  warnings?: string[]
}

interface Citation {
  n: number
  document_id: string
  document_name: string
  chunk_index: number
  heading?: string | null
  excerpt: string
  score: number
}

export default function Knowledge() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Knowledge" description="Select a workspace to manage knowledge" wsId={wsId}>
      {(wsId) => <KnowledgeContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function KnowledgeContent({ wsId }: { wsId: string }) {
  const isGuest = useIsGuest()
  const { canWrite } = useWorkspaceRole(wsId)
  const [docSearch, setDocSearch] = useState('')
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [content, setContent] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [query, setQuery] = useState('')
  const [citations, setCitations] = useState<Citation[] | null>(null)
  const [openDoc, setOpenDoc] = useState<string | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: keys.knowledgeDocuments(wsId),
    queryFn: () =>
      api.get<{ documents: Doc[] }>(`/workspaces/${wsId}/knowledge/documents`).then((r) => r.data),
  })
  const documents: Doc[] = data?.documents || []
  const filteredDocuments = documents.filter((d) => d.name.toLowerCase().includes(docSearch.trim().toLowerCase()))

  const { data: chunkData } = useQuery({
    queryKey: keys.knowledgeChunks(wsId, openDoc),
    queryFn: () =>
      api
        .get<{ chunks: Chunk[] }>(`/workspaces/${wsId}/knowledge/documents/${openDoc}/chunks`)
        .then((r) => r.data),
    enabled: !!openDoc,
  })

  const runPreview = useMutation({
    mutationFn: () =>
      api
        .post<Preview>(`/workspaces/${wsId}/knowledge/parse-preview`, { name, content })
        .then((r) => r.data),
    onSuccess: (data) => setPreview(data),
    onError: (err: unknown) => toast.error('Parse failed', apiErrorMessage(err)),
  })

  const ingest = useMutation({
    mutationFn: () =>
      api
        .post(`/workspaces/${wsId}/knowledge/documents`, { name, content })
        .then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.knowledgeDocuments(wsId) })
      setPreview(null)
      setName('')
      setContent('')
      toast.success('Document added', 'Agents with knowledge on can cite it now.')
    },
    onError: (err: unknown) => toast.error('Could not add document', apiErrorMessage(err)),
  })

  const remove = useMutation({
    mutationFn: (id: string) =>
      api.delete(`/workspaces/${wsId}/knowledge/documents/${id}`).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.knowledgeDocuments(wsId) })
      setOpenDoc(null)
      toast.success('Document deleted', 'Its chunks stop answering at once.')
    },
    onError: (err: unknown) => toast.error('Could not delete', apiErrorMessage(err)),
  })

  const search = useMutation({
    mutationFn: () =>
      api
        .get<{ citations: Citation[]; sufficient: boolean }>(
          `/workspaces/${wsId}/knowledge/search`,
          { params: { q: query } },
        )
        .then((r) => r.data),
    onSuccess: (data) => setCitations(data.citations),
    onError: (err: unknown) => toast.error('Search failed', apiErrorMessage(err)),
  })

  const onFile = async (file: File | undefined) => {
    if (!file) return
    setName(file.name)
    setContent(await file.text())
    setPreview(null)
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Knowledge"
        subtitle="Documents agents can cite, chunk by chunk"
        workspacePicker
        actions={<Link to="/memory" className="btn-secondary inline-flex items-center gap-2 text-sm"><BrainIcon size={14} />Memory</Link>}
      />
      {isGuest && (
        <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
          Read-only demo knowledge. Search works here.{' '}
          <Link to="/login?next=/knowledge&reason=Adding+knowledge+needs+an+account" className="text-primary-400 hover:underline">Sign in</Link>{' '}
          to add your own documents.
        </p>
      )}

      {!isGuest && canWrite && <div className="glass-panel p-5 space-y-3">
        <h3 className="font-medium flex items-center gap-2">
          <FileTextIcon size={16} /> Add a document
        </h3>
        <p className="text-sm text-surface-400">
          Paste text or Markdown, or pick a .txt / .md / .csv / .json file.
          Preview shows the exact chunks first. Nothing is stored until you
          add it, and the stored chunks are the ones you previewed.
        </p>
        <input
          type="text"
          placeholder="Document name, e.g. refund-policy.md"
          value={name}
          onChange={(e) => { setName(e.target.value); setPreview(null) }}
          className="input-field w-full"
          data-testid="knowledge-name"
        />
        <textarea
          placeholder="Paste the document text here…"
          value={content}
          onChange={(e) => { setContent(e.target.value); setPreview(null) }}
          className="input-field w-full min-h-[140px] font-mono text-sm"
          data-testid="knowledge-content"
        />
        <div className="flex flex-wrap items-center gap-2">
          <label className="btn-secondary text-sm cursor-pointer">
            Pick a text file
            <input
              type="file"
              accept=".txt,.md,.markdown,.csv,.json,.log,.rst,text/*"
              className="hidden"
              onChange={(e) => void onFile(e.target.files?.[0])}
            />
          </label>
          <button
            type="button"
            className="btn-secondary"
            disabled={!name.trim() || !content.trim() || runPreview.isPending}
            onClick={() => runPreview.mutate()}
            data-testid="knowledge-preview"
          >
            {runPreview.isPending ? 'Parsing…' : 'Preview chunks'}
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={!preview || ingest.isPending}
            onClick={() => ingest.mutate()}
            data-testid="knowledge-ingest"
            title={preview ? 'Store the previewed chunks' : 'Preview first, so you see the chunks before they are stored'}
          >
            {ingest.isPending ? 'Adding…' : 'Add document'}
          </button>
        </div>
        {preview && (
          <div className="space-y-2" data-testid="knowledge-preview-result">
            <p className="text-sm text-surface-300">
              {preview.chunk_count} chunk{preview.chunk_count === 1 ? '' : 's'} from{' '}
              {preview.char_count} chars
              {preview.chunks_truncated ? ' (showing the first 50)' : ''}
            </p>
            {preview.warnings.map((w) => (
              <p key={w} className="text-sm text-amber-400">{w}</p>
            ))}
            <div className="space-y-2 max-h-80 overflow-y-auto">
              {preview.chunks.map((chunk) => (
                <div key={chunk.index} className="rounded-xl bg-surface-800/50 p-3">
                  <p className="text-[11px] text-surface-500">
                    Chunk {chunk.index}
                    {chunk.heading ? ` · ${chunk.heading}` : ''} · chars{' '}
                    {chunk.char_start}–{chunk.char_end}
                  </p>
                  <p className="text-sm text-surface-300 whitespace-pre-wrap mt-1">{chunk.text}</p>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>}

      <div className="glass-panel p-5 space-y-3">
        <h3 className="font-medium flex items-center gap-2">
          <SearchIcon size={16} /> Test search
        </h3>
        <p className="text-sm text-surface-400">
          The same keyword retrieval agents use. Results are the exact chunks
          an answer would cite, numbered the same way.
        </p>
        <div className="flex gap-2">
          <input
            type="text"
            placeholder="Ask what the documents should answer…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && query.trim()) search.mutate() }}
            className="input-field flex-1"
            data-testid="knowledge-search-input"
          />
          <button
            type="button"
            className="btn-primary"
            disabled={!query.trim() || search.isPending}
            onClick={() => search.mutate()}
            data-testid="knowledge-search"
          >
            Search
          </button>
        </div>
        {citations !== null && citations.length === 0 && (
          <p className="text-sm text-surface-500" data-testid="knowledge-no-citations">
            No matching source. An agent would say the sources are insufficient
            instead of guessing.
          </p>
        )}
        {citations?.map((cite) => (
          <div key={cite.n} className="rounded-xl bg-surface-800/50 p-3" data-testid="knowledge-citation">
            <p className="text-xs text-surface-400">
              [{cite.n}] {cite.document_name}
              {cite.heading ? ` / ${cite.heading}` : ''} · chunk {cite.chunk_index}
            </p>
            <p className="text-sm text-surface-300 whitespace-pre-wrap mt-1">{cite.excerpt}</p>
          </div>
        ))}
      </div>

      <div className="glass-panel p-5 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-medium flex items-center gap-2"><LayersIcon size={16} />Documents</h3>
          <input type="text" placeholder="Search documents..." value={docSearch} onChange={(e) => setDocSearch(e.target.value)} className="input-field max-w-xs py-1.5 text-sm" aria-label="Search documents" />
        </div>
        {isLoading ? (
          <p className="text-sm text-surface-500">Loading…</p>
        ) : filteredDocuments.length === 0 ? (
          <EmptyState
            icon={<LayersIcon size={24} />}
            title={documents.length === 0 ? 'No documents yet' : 'No matching documents'}
            description={documents.length === 0 ? (isGuest ? 'No demo documents are seeded yet. Sign in to add your own.' : "Add one above, preview its chunks, then turn on Use workspace knowledge in an agent's Edit form.") : 'Nothing matches that search.'}
          />
        ) : (
          <div className="space-y-2">
            {filteredDocuments.map((doc) => (
              <div key={doc.id} className="rounded-xl bg-surface-800/50 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-sm">{doc.name}</span>
                  <span className="chip text-[11px]">{doc.chunk_count} chunk{doc.chunk_count === 1 ? '' : 's'}</span>
                  <span className="text-[11px] text-surface-500">{doc.char_count} chars</span>
                  <span className="flex-1" />
                  <button
                    type="button"
                    className="btn-secondary text-xs py-1 px-2"
                    onClick={() => setOpenDoc(openDoc === doc.id ? null : doc.id)}
                  >
                    {openDoc === doc.id ? 'Hide chunks' : 'Show chunks'}
                  </button>
                  {!isGuest && canWrite && <button
                    type="button"
                    className="btn-secondary text-xs py-1 px-2 text-red-400"
                    onClick={() =>
                      confirm.danger(
                        'Delete document?',
                        `"${doc.name}" and its chunks are deleted. Agents stop citing it at once.`,
                        async () => remove.mutate(doc.id),
                        'Delete document',
                      )
                    }
                  >
                    <Trash2Icon size={12} /> Delete
                  </button>}
                </div>
                {(doc.warnings || []).map((w) => (
                  <p key={w} className="text-xs text-amber-400 mt-1">{w}</p>
                ))}
                {openDoc === doc.id && (
                  <div className="space-y-2 mt-3 max-h-80 overflow-y-auto">
                    {(chunkData?.chunks || []).map((chunk) => (
                      <div key={chunk.index} className="rounded-lg bg-surface-900/60 p-3">
                        <p className="text-[11px] text-surface-500">
                          Chunk {chunk.index}
                          {chunk.heading ? ` · ${chunk.heading}` : ''}
                        </p>
                        <p className="text-sm text-surface-300 whitespace-pre-wrap mt-1">{chunk.text}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
