import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/types/api'

/** One-click starter pack for a fresh workspace (batch 12).
 * Real tools (weather, currency, QR), agents, prompts and a workflow
 * in the user's own workspace. Idempotent on the server. Guests never
 * see this: Dashboard only renders it signed-in. */
export default function StarterPackCard({ wsId }: { wsId: string }) {
  const qc = useQueryClient()
  const { data: status } = useQuery({
    queryKey: keys.starterPack(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/starter-pack`).then((r) => r.data),
    enabled: !!wsId,
    retry: false,
  })
  const install = useMutation({
    mutationFn: () => api.post(`/workspaces/${wsId}/starter-pack`).then((r) => r.data),
    onSuccess: () => {
      toast.success('Starter pack installed', 'Agents, tools, prompts and a workflow are ready in this workspace.')
      qc.invalidateQueries()
    },
    onError: (err: unknown) => toast.error('Starter pack failed', apiErrorDetail(err)),
  })

  if (!wsId || status?.complete) return null
  return (
    <section className="glass-panel p-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="min-w-0">
        <h3 className="font-medium text-sm">Start with a working pack</h3>
        <p className="text-sm text-surface-400 mt-1">
          Weather, currency and QR tools, three agents bound to real tools,
          prompt templates and a Morning Brief workflow. One click, your
          workspace only, safe to run twice.
        </p>
      </div>
      <button
        onClick={() => install.mutate()}
        disabled={install.isPending}
        className="btn-primary flex-shrink-0 disabled:opacity-50"
      >
        {install.isPending ? 'Installing…' : 'Install starter pack'}
      </button>
    </section>
  )
}
