import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { KeyIcon, PlusIcon, Trash2Icon } from '@/components/Icons'
import api from '@/services/api'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import CreateModal from '@/components/CreateModal'
import { SkeletonCard } from '@/components/Skeleton'
import RequireWorkspace from '@/components/RequireWorkspace'
import { useWorkspaceId } from '@/hooks/useWorkspaceId'
import { confirm } from '@/components/ConfirmDialog'

interface Secret { id: string; name: string; slug: string; description?: string; environment?: string; provider?: string; created_at: string }

export default function Secrets() {
  const wsId = useWorkspaceId()
  return (
    <RequireWorkspace title="Secrets" description="Select a workspace to view secrets" wsId={wsId}>
      {(wsId) => <SecretsContent wsId={wsId} />}
    </RequireWorkspace>
  )
}

function SecretsContent({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [form, setForm] = useState({ name: '', slug: '', description: '', value: '', environment: '', provider: 'generic' })

  const { data: secrets, isLoading } = useQuery({
    queryKey: ['secrets', wsId],
    queryFn: () => api.get(`/workspaces/${wsId}/secrets/`).then((r) => r.data),
    enabled: !!wsId,
  })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: (d: typeof form) => api.post(`/workspaces/${wsId}/secrets/`, d).then((r) => r.data),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['secrets', wsId] }); qc.invalidateQueries({ queryKey: ['dashboard-stats'] }); setShowCreate(false); setForm({ name: '', slug: '', description: '', value: '', environment: '', provider: 'generic' }) },
  })

  const { mutate: remove } = useMutation({
    mutationFn: (id: string) => api.delete(`/workspaces/${wsId}/secrets/${id}`),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['secrets', wsId] }); qc.invalidateQueries({ queryKey: ['dashboard-stats'] }) },
  })

  const list: Secret[] = Array.isArray(secrets) ? secrets : []


  return (
    <div className="space-y-6">
      <PageHeader
        title="Secrets"
        subtitle={`${list.length} secret${list.length !== 1 ? 's' : ''}`}
        workspacePicker
        actions={<button onClick={() => setShowCreate(true)} className="btn-primary flex items-center gap-2"><PlusIcon size={16} />New Secret</button>}
      />
      {isLoading ? (
        <div className="grid gap-3">{[1, 2, 3].map((i) => <SkeletonCard key={i} />)}</div>
      ) : list.length === 0 ? (
        <EmptyState
          icon={<KeyIcon size={24} />}
          title="No secrets yet"
          description="Store encrypted API keys and credentials"
          action={<button onClick={() => setShowCreate(true)} className="btn-primary">Add Secret</button>}
        />
      ) : (
        <div className="grid gap-3">{list.map((sec) => (
          <div key={sec.id} className="card flex items-center justify-between group">
            <div className="flex items-center gap-4">
              <div className="w-10 h-10 rounded-xl bg-amber-500/10 border border-amber-500/10 flex items-center justify-center"><KeyIcon size={18} className="text-amber-400" /></div>
              <div><p className="font-medium">{sec.name}</p><p className="text-xs text-surface-500">/{sec.slug}{sec.environment ? ` · ${sec.environment}` : ''}</p></div>
            </div>
            <button onClick={() => confirm.danger('Delete Secret?', `Delete "${sec.name}"? This cannot be undone.`, async () => remove(sec.id))} className="w-8 h-8 rounded-lg flex items-center justify-center hover:bg-red-500/10 text-surface-500 hover:text-red-400 transition-all">
              <Trash2Icon size={14} />
            </button>
          </div>
        ))}</div>
      )}
      {showCreate && (
        <CreateModal
          title="Add Secret"
          onClose={() => setShowCreate(false)}
          footer={
            <>
              <button onClick={() => setShowCreate(false)} className="btn-secondary flex-1">Cancel</button>
              <button onClick={() => create(form)} disabled={!form.name.trim() || !form.value.trim() || creating} className="btn-primary flex-1 flex items-center justify-center gap-2">
                {creating ? <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> : <><PlusIcon size={16} />Add</>}
              </button>
            </>
          }
        >
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Name</label><input type="text" placeholder="OpenAI API KeyIcon" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Slug</label><input type="text" placeholder="openai-key" value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Value <span className="text-red-400">*encrypted at rest</span></label><input type="password" placeholder="sk-..." value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} className="input-field" /></div>
              <div><label className="block text-sm font-medium text-surface-300 mb-1.5">Environment</label><select value={form.environment} onChange={(e) => setForm({ ...form, environment: e.target.value })} className="input-field"><option value="">Any</option><option value="development">Development</option><option value="staging">Staging</option><option value="production">Production</option></select></div>
        </CreateModal>
      )}
    </div>
  )
}
