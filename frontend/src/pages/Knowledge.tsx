import { useEffect, useState } from 'react'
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
import { plural } from '@/utils/plural'

interface Chunk {
  index: number
  text: string
  char_start: number
  char_end: number
  heading?: string | null
  page_number?: number | null
}

interface Preview {
  name: string
  source_format?: string
  page_count?: number
  char_count: number
  chunk_count: number
  chunks: Chunk[]
  chunks_truncated: boolean
  warnings: string[]
}

interface Doc {
  id: string
  name: string
  source_format?: string
  page_count?: number
  char_count: number
  chunk_count: number
  created_at?: string
  warnings?: string[]
  embedding_model?: string | null
  embedded_chunk_count?: number
}

interface EmbeddingStatus {
  configured: boolean
  provider?: string | null
  model?: string | null
  available_providers: string[]
  provider_available?: boolean
  warning?: string | null
  embedded_chunks: number
  total_chunks: number
}

interface Citation {
  n: number
  document_id: string
  document_name: string
  chunk_index: number
  heading?: string | null
  page_number?: number | null
  excerpt: string
  score: number
  match?: 'keyword' | 'semantic' | 'hybrid'
  similarity?: number | null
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
  const { canWrite, canAdmin } = useWorkspaceRole(wsId)
  const [docSearch, setDocSearch] = useState('')
  const qc = useQueryClient()
  const [name, setName] = useState('')
  const [content, setContent] = useState('')
  const [pdfFile, setPdfFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [query, setQuery] = useState('')
  const [citations, setCitations] = useState<Citation[] | null>(null)
  const [searchError, setSearchError] = useState('')
  const [searchElapsed, setSearchElapsed] = useState(0)
  const [openDoc, setOpenDoc] = useState<string | null>(null)
  const [embedProvider, setEmbedProvider] = useState('')
  const [embedModel, setEmbedModel] = useState('')

  const { data, isLoading } = useQuery({
    queryKey: keys.knowledgeDocuments(wsId),
    queryFn: () =>
      api.get<{ documents: Doc[] }>(`/workspaces/${wsId}/knowledge/documents`).then((r) => r.data),
  })
  const { data: embeddingStatus } = useQuery({
    queryKey: keys.knowledgeEmbeddings(wsId),
    queryFn: () =>
      api
        .get<EmbeddingStatus>(`/workspaces/${wsId}/knowledge/embeddings/status`)
        .then((r) => r.data),
    enabled: !isGuest,
  })
  useEffect(() => {
    if (embeddingStatus?.provider) setEmbedProvider(embeddingStatus.provider)
    if (embeddingStatus?.model) setEmbedModel(embeddingStatus.model)
  }, [embeddingStatus?.provider, embeddingStatus?.model])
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
    mutationFn: () => {
      if (pdfFile) {
        const fd = new FormData()
        fd.append('file', pdfFile)
        return api
          .post<Preview>(`/workspaces/${wsId}/knowledge/parse-preview/pdf`, fd, {
            headers: { 'Content-Type': 'multipart/form-data' },
          })
          .then((r) => r.data)
      }
      return api
        .post<Preview>(`/workspaces/${wsId}/knowledge/parse-preview`, { name, content })
        .then((r) => r.data)
    },
    onSuccess: (data) => setPreview(data),
    onError: (err: unknown) => toast.error('Parse failed', apiErrorMessage(err)),
  })

  const ingest = useMutation({
    mutationFn: () => {
      if (pdfFile) {
        const fd = new FormData()
        fd.append('file', pdfFile)
        return api
          .post<Doc>(`/workspaces/${wsId}/knowledge/documents/pdf`, fd, {
            headers: { 'Content-Type': 'multipart/form-data' },
          })
          .then((r) => r.data)
      }
      return api
        .post<Doc>(`/workspaces/${wsId}/knowledge/documents`, { name, content })
        .then((r) => r.data)
    },
    onSuccess: (doc) => {
      // Citations from the last search predate this document; drop
      // them so they never read as current results (#455).
      setCitations(null)
      qc.invalidateQueries({ queryKey: keys.knowledgeDocuments(wsId) })
      // Ingest changes chunk and embedded counts, so the semantic
      // panel must refetch too or it keeps showing pre-ingest totals.
      qc.invalidateQueries({ queryKey: keys.knowledgeEmbeddings(wsId) })
      setPreview(null)
      setName('')
      setContent('')
      setPdfFile(null)
      const warnings = doc?.warnings || []
      const embedded =
        doc?.embedded_chunk_count != null
          ? ` ${doc.embedded_chunk_count} of ${doc.chunk_count} chunk${doc.chunk_count === 1 ? '' : 's'} embedded.`
          : ''
      if (warnings.length) {
        toast.warning(
          'Document added with warnings',
          `${warnings.join(' ')}${embedded}`,
        )
      } else {
        toast.success(
          'Document added',
          `Agents with knowledge on can cite it now.${embedded}`,
        )
      }
    },
    onError: (err: unknown) => toast.error('Could not add document', apiErrorMessage(err)),
  })

  const remove = useMutation({
    mutationFn: (id: string) =>
      api.delete(`/workspaces/${wsId}/knowledge/documents/${id}`).then((r) => r.data),
    onSuccess: () => {
      // Citations may point at the deleted document; clear them.
      setCitations(null)
      qc.invalidateQueries({ queryKey: keys.knowledgeDocuments(wsId) })
      qc.invalidateQueries({ queryKey: keys.knowledgeEmbeddings(wsId) })
      setOpenDoc(null)
      toast.success('Document deleted', 'Its chunks stop answering at once.')
    },
    onError: (err: unknown) => toast.error('Could not delete', apiErrorMessage(err)),
  })

  const saveEmbeddingConfig = useMutation({
    mutationFn: (body: { provider?: string; model?: string }) =>
      api
        .put<EmbeddingStatus>(`/workspaces/${wsId}/knowledge/embeddings/config`, body)
        .then((r) => r.data),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: keys.knowledgeEmbeddings(wsId) })
      toast.success(
        data.configured ? 'Semantic search on' : 'Semantic search off',
        data.configured
          ? 'New documents embed on add. Reindex fills in older chunks.'
          : 'Search is keyword-only again.',
      )
    },
    onError: (err: unknown) => toast.error('Could not save', apiErrorMessage(err)),
  })

  const reindex = useMutation({
    mutationFn: () =>
      api
        .post<{ embedded: number; skipped: number; total_chunks: number }>(
          `/workspaces/${wsId}/knowledge/embeddings/reindex`,
        )
        .then((r) => r.data),
    onSuccess: (data) => {
      setCitations(null)
      qc.invalidateQueries({ queryKey: keys.knowledgeEmbeddings(wsId) })
      qc.invalidateQueries({ queryKey: keys.knowledgeDocuments(wsId) })
      toast.success(
        'Reindex done',
        `${data.embedded} chunk${data.embedded === 1 ? '' : 's'} embedded, ${data.skipped} already current.`,
      )
    },
    onError: (err: unknown) => toast.error('Reindex failed', apiErrorMessage(err)),
  })

  const search = useMutation({
    mutationFn: () =>
      api
        .get<{ citations: Citation[]; sufficient: boolean }>(
          `/workspaces/${wsId}/knowledge/search`,
          { params: { q: query } },
        )
        .then((r) => r.data),
    onMutate: () => { setSearchError(''); setSearchElapsed(0) },
    onSuccess: (data) => setCitations(data.citations),
    onError: (err: unknown) => {
      const message = apiErrorMessage(err)
      setSearchError(message)
      toast.error('Search failed', message)
    },
  })
  // Search progress (#537): a semantic search can run 10s or more
  // with the button as the only sign anything is happening. Count
  // the seconds out loud while it runs.
  useEffect(() => {
    if (!search.isPending) return
    const started = Date.now()
    const timer = window.setInterval(
      () => setSearchElapsed(Math.floor((Date.now() - started) / 1000)),
      500,
    )
    return () => window.clearInterval(timer)
  }, [search.isPending])

  const onFile = async (file: File | undefined) => {
    if (!file) return
    setName(file.name)
    setContent(await file.text())
    setPdfFile(null)
    setPreview(null)
  }

  const onPdfFile = (file: File | undefined) => {
    if (!file) return
    setName(file.name)
    setContent('')
    setPdfFile(file)
    setPreview(null)
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Knowledge"
        subtitle="Documents agents can cite, chunk by chunk"
        workspacePicker
        actions={(
          <span className="inline-flex items-center gap-2">
            {isGuest && (
              <Link to="/login?next=/knowledge&reason=Adding+knowledge+needs+an+account" className="btn-primary inline-flex items-center gap-2 text-sm" title="Adding knowledge needs an account">Sign in to create</Link>
            )}
            <Link to="/memory" className="btn-secondary inline-flex items-center gap-2 text-sm"><BrainIcon size={14} />Memory</Link>
          </span>
        )}
      />
      {isGuest && (
        <p className="text-sm text-surface-400 rounded-xl border border-surface-700/30 bg-surface-800/40 px-4 py-3">
          Read-only demo knowledge. Search works here.{' '}
          <Link to="/login?next=/knowledge&reason=Adding+knowledge+needs+an+account" className="text-primary-400 hover:underline">Sign in to create</Link>{' '}
          your own documents.
        </p>
      )}

      {!isGuest && canWrite && <div className="glass-panel p-5 space-y-3">
        <h3 className="font-medium flex items-center gap-2">
          <FileTextIcon size={16} /> Add a document
        </h3>
        <p className="text-sm text-surface-400">
          Paste text or Markdown, or pick a .txt / .md / .csv / .json file,
          or a PDF (text extracted page by page, citations carry the page
          number; scanned PDFs need OCR first, there is none here).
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
          onChange={(e) => { setContent(e.target.value); setPdfFile(null); setPreview(null) }}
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
          <label className="btn-secondary text-sm cursor-pointer">
            Pick a PDF
            <input
              type="file"
              accept=".pdf,application/pdf"
              className="hidden"
              data-testid="knowledge-pdf-file"
              onChange={(e) => onPdfFile(e.target.files?.[0])}
            />
          </label>
          {pdfFile && (
            <span className="text-sm text-surface-400" data-testid="knowledge-pdf-name">
              {pdfFile.name} selected. Preview extracts its text.
            </span>
          )}
          <button
            type="button"
            className="btn-secondary"
            disabled={!name.trim() || (!content.trim() && !pdfFile) || runPreview.isPending}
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
              {preview.page_count ? ` across ${preview.page_count} page${preview.page_count === 1 ? '' : 's'}` : ''}
              {preview.chunks_truncated ? ' (showing the first 50)' : ''}
            </p>
            {preview.warnings.map((w) => (
              <p key={w} className="text-sm text-amber-400 break-words">{w}</p>
            ))}
            <div className="space-y-2 max-h-80 overflow-y-auto">
              {preview.chunks.map((chunk) => (
                <div key={chunk.index} className="rounded-xl bg-surface-800/50 p-3">
                  <p className="text-[11px] text-surface-500">
                    Chunk {chunk.index}
                    {chunk.page_number ? ` · page ${chunk.page_number}` : ''}
                    {chunk.heading ? ` · ${chunk.heading}` : ''} · chars{' '}
                    {chunk.char_start}–{chunk.char_end}
                  </p>
                  <p className="text-sm text-surface-300 whitespace-pre-wrap break-words mt-1">{chunk.text}</p>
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
          The same retrieval agents use
          {embeddingStatus?.configured
            ? ' (keyword plus semantic similarity)'
            : ' (keyword only)'}
          . Results are the exact chunks an answer would cite, numbered the
          same way.
        </p>
        <div className="flex gap-2">
          <input
            type="text"
            placeholder="Ask what the documents should answer…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && query.trim()) search.mutate() }}
            className="input-field flex-1 min-w-0"
            data-testid="knowledge-search-input"
          />
          <button
            type="button"
            className="btn-primary"
            disabled={!query.trim() || search.isPending}
            onClick={() => search.mutate()}
            data-testid="knowledge-search"
            aria-busy={search.isPending}
          >
            {search.isPending ? 'Searching...' : 'Search'}
          </button>
        </div>
        {search.isPending && (
          <p role="status" data-testid="knowledge-search-progress" className="flex items-center gap-2 text-sm text-surface-400">
            <span className="w-3.5 h-3.5 border-2 border-surface-500/40 border-t-surface-300 rounded-full animate-spin" aria-hidden="true" />
            Searching your documents{searchElapsed > 0 ? `, ${searchElapsed}s so far` : ''}. Semantic search can take a few seconds.
          </p>
        )}
        {searchError && !search.isPending && (
          <p role="alert" data-testid="knowledge-search-error" className="text-sm text-red-300">
            Search failed: {searchError}
          </p>
        )}
        {citations !== null && citations.length === 0 && (
          <p className="text-sm text-surface-500" data-testid="knowledge-no-citations">
            No matching source. An agent would say the sources are insufficient
            instead of guessing.
          </p>
        )}
        {citations?.map((cite) => (
          <div key={cite.n} className="rounded-xl bg-surface-800/50 p-3" data-testid="knowledge-citation">
            <p className="text-xs text-surface-400 break-words">
              [{cite.n}] {cite.document_name}
              {cite.heading ? ` / ${cite.heading}` : ''}
              {cite.page_number ? ` · page ${cite.page_number}` : ''} · chunk {cite.chunk_index}
              {cite.match && (
                <span className="chip text-[11px] ml-2" data-testid="knowledge-citation-match">
                  {cite.match}
                  {cite.similarity != null
                    ? ` · ${Math.round(cite.similarity * 100)}% similar`
                    : ''}
                </span>
              )}
            </p>
            <p className="text-sm text-surface-300 whitespace-pre-wrap break-words mt-1">{cite.excerpt}</p>
          </div>
        ))}
      </div>

      {!isGuest && (
        <div className="glass-panel p-5 space-y-3" data-testid="knowledge-embeddings">
          <h3 className="font-medium flex items-center gap-2">
            <BrainIcon size={16} /> Semantic search
          </h3>
          <p className="text-sm text-surface-400">
            Optional. Keyword search only finds chunks that share words with
            the question. With embeddings on, a paraphrased question can cite
            the right chunk by meaning. It reuses a provider key you already
            configured (OpenAI-compatible /embeddings, e.g.
            text-embedding-3-small or mistral-embed) and spends that
            provider's quota on ingest and search.
          </p>
          {embeddingStatus && (
            <p className="text-sm text-surface-300" data-testid="knowledge-embedding-status">
              {embeddingStatus.configured
                ? `On: ${embeddingStatus.provider} / ${embeddingStatus.model} · ${embeddingStatus.embedded_chunks} of ${plural(embeddingStatus.total_chunks, 'chunk')} embedded`
                : `Off (optional): keyword search still works · ${plural(embeddingStatus.total_chunks, 'chunk')} stored`}
            </p>
          )}
          {embeddingStatus?.warning && (
            <p className="text-sm text-amber-400" data-testid="knowledge-embedding-warning">
              {embeddingStatus.warning}
            </p>
          )}
          {embeddingStatus && (embeddingStatus.available_providers || []).length === 0 ? (
            <p className="text-sm text-surface-400">
              No provider key is configured yet.{' '}
              <Link to="/providers" className="text-primary-400 hover:underline">
                Add one on the Providers page
              </Link>{' '}
              first, then pick it here.
            </p>
          ) : canAdmin ? (
            <div className="flex flex-wrap items-center gap-2">
              <select
                className="input-field w-auto"
                value={embedProvider}
                onChange={(e) => setEmbedProvider(e.target.value)}
                data-testid="knowledge-embedding-provider"
                aria-label="Embedding provider"
              >
                <option value="">Pick a provider</option>
                {Array.from(
                  new Set([
                    ...(embeddingStatus?.available_providers || []),
                    ...(embeddingStatus?.provider ? [embeddingStatus.provider] : []),
                    ...(embedProvider ? [embedProvider] : []),
                  ]),
                ).map((provider) => (
                  <option key={provider} value={provider}>
                    {provider}
                    {provider === embeddingStatus?.provider ? ' (current)' : ''}
                    {embeddingStatus?.provider_available === false &&
                    provider === embeddingStatus?.provider
                      ? ' - no key'
                      : ''}
                  </option>
                ))}
              </select>
              <input
                type="text"
                className="input-field w-auto flex-1 min-w-[180px]"
                placeholder={
                  embedProvider === 'mistral'
                    ? 'Embedding model, e.g. mistral-embed'
                    : embedProvider === 'openai'
                      ? 'Embedding model, e.g. text-embedding-3-small'
                      : 'Embedding model for this provider'
                }
                value={embedModel}
                onChange={(e) => setEmbedModel(e.target.value)}
                data-testid="knowledge-embedding-model"
              />
              <button
                type="button"
                className="btn-primary"
                disabled={
                  !embedProvider || !embedModel.trim() || saveEmbeddingConfig.isPending
                }
                onClick={() =>
                  saveEmbeddingConfig.mutate({
                    provider: embedProvider,
                    model: embedModel.trim(),
                  })
                }
                data-testid="knowledge-embedding-save"
              >
                {embeddingStatus?.configured ? 'Save' : 'Turn on'}
              </button>
              {(!embedProvider || !embedModel.trim()) && (
                <span className="text-xs text-surface-500">
                  Pick a provider and enter its embedding model to turn this on.
                </span>
              )}
              {embeddingStatus?.configured && (
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={saveEmbeddingConfig.isPending}
                  onClick={() => saveEmbeddingConfig.mutate({})}
                  data-testid="knowledge-embedding-clear"
                >
                  Turn off
                </button>
              )}
            </div>
          ) : (
            <p className="text-sm text-surface-500">
              A workspace admin can turn this on.
            </p>
          )}
          {embeddingStatus?.configured && canWrite && (
            <button
              type="button"
              className="btn-secondary text-sm"
              disabled={reindex.isPending}
              onClick={() => reindex.mutate()}
              data-testid="knowledge-embedding-reindex"
              title="Embed chunks added before semantic search was on, or after a model change"
            >
              {reindex.isPending ? 'Embedding…' : 'Embed missing chunks'}
            </button>
          )}
        </div>
      )}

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
                  <span className="font-medium text-sm min-w-0 break-words">{doc.name}</span>
                  <span className="chip text-[11px]">{doc.chunk_count} chunk{doc.chunk_count === 1 ? '' : 's'}</span>
                  {doc.source_format === 'pdf' && (
                    <span className="chip text-[11px]">PDF{doc.page_count ? ` · ${doc.page_count} pages` : ''}</span>
                  )}
                  {doc.embedding_model && (
                    <span className="chip text-[11px]">
                      {doc.embedded_chunk_count ?? 0}/{doc.chunk_count} embedded
                    </span>
                  )}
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
                  <p key={w} className="text-xs text-amber-400 mt-1 break-words">{w}</p>
                ))}
                {openDoc === doc.id && (
                  <div className="space-y-2 mt-3 max-h-80 overflow-y-auto">
                    {(chunkData?.chunks || []).map((chunk) => (
                      <div key={chunk.index} className="rounded-lg bg-surface-900/60 p-3">
                        <p className="text-[11px] text-surface-500">
                          Chunk {chunk.index}
                          {chunk.page_number ? ` · page ${chunk.page_number}` : ''}
                          {chunk.heading ? ` · ${chunk.heading}` : ''}
                        </p>
                        <p className="text-sm text-surface-300 whitespace-pre-wrap break-words mt-1">{chunk.text}</p>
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
