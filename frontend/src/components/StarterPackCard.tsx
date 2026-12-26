import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { toast } from '@/stores/toastStore'
import { apiErrorDetail } from '@/types/api'

interface StarterContents {
  tools?: string[]
  agents?: string[]
  prompts?: string[]
  workflows?: string[]
}

// Fallback when an older backend does not send contents yet. Keep in
// step with starter_pack_service.starter_contents().
const FALLBACK_CONTENTS: Required<StarterContents> = {
  tools: ['Weather (Open-Meteo)', 'Currency Rates (Frankfurter)', 'QR Code (QRServer)'],
  agents: ['Daily Helper', 'Research Starter', 'Writing Starter'],
  prompts: ['Starter: Daily brief', 'Starter: Research note', 'Starter: Rewrite plainly'],
  workflows: ['Morning Brief (starter)'],
}

const GROUPS: Array<[keyof StarterContents, string]> = [
  ['tools', 'Tools'],
  ['agents', 'Agents'],
  ['prompts', 'Prompts'],
  ['workflows', 'Workflow'],
]

/** One-click starter pack for a fresh workspace (batch 12).
 * Real tools (weather, currency, QR), agents, prompts and a workflow
 * in the user's own workspace. Idempotent on the server. Guests see
 * a preview with a sign-in action (#462): hiding it entirely made
 * the pack undiscoverable in the demo. */
export default function StarterPackCard({ wsId, guest = false }: { wsId: string; guest?: boolean }) {
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState(false)
  const { data: status } = useQuery({
    queryKey: keys.starterPack(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/starter-pack`).then((r) => r.data),
    enabled: !!wsId && !guest,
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

  if (!guest && (!wsId || status?.complete)) return null
  const contents: StarterContents = status?.contents ?? FALLBACK_CONTENTS
  return (
    <section className="glass-panel p-5 flex flex-col gap-3">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h3 className="font-medium text-sm">Starter pack: start with a working pack</h3>
          <p className="text-sm text-surface-400 mt-1">
            Weather, currency and QR tools, three agents bound to real tools,
            prompt templates and a Morning Brief workflow. One click, your
            workspace only, safe to run twice.
          </p>
          <button
            type="button"
            aria-expanded={expanded}
            onClick={() => setExpanded((v) => !v)}
            className="mt-2 text-xs font-medium text-primary-400 hover:text-primary-300 underline underline-offset-2"
          >
            {expanded ? 'Hide contents' : "See what's inside"}
          </button>
        </div>
        {guest ? (
          <Link
            to="/login?next=/dashboard&reason=Installing+the+starter+pack+needs+an+account"
            className="btn-primary flex-shrink-0 text-center"
          >
            Sign in to install starter pack
          </Link>
        ) : (
          <button
            onClick={() => install.mutate()}
            disabled={install.isPending}
            className="btn-primary flex-shrink-0 disabled:opacity-50"
          >
            {install.isPending ? 'Installing…' : 'Install starter pack'}
          </button>
        )}
      </div>
      {expanded && (
        <dl className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4" data-testid="starter-pack-contents">
          {GROUPS.map(([key, label]) => {
            const names = contents[key]?.length ? contents[key] : FALLBACK_CONTENTS[key]
            return (
              <div key={key} className="min-w-0">
                <dt className="text-xs font-semibold uppercase tracking-wide text-surface-500">{label}</dt>
                <dd>
                  <ul className="mt-1 space-y-0.5 text-surface-300">
                    {names.map((name) => (
                      <li key={name} className="break-words">{name}</li>
                    ))}
                  </ul>
                </dd>
              </div>
            )
          })}
        </dl>
      )}
    </section>
  )
}
