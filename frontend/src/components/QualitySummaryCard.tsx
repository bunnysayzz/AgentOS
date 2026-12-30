import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import api from '@/services/api'
import { keys } from '@/api/keys'
import { ClipboardCheckIcon } from '@/components/Icons'

/** Dashboard block for batch 15 (#502): pending annotations, online
 * judge score, alert rules. Signed-in only; the caller gates guests
 * out, and a failed read renders nothing rather than fake zeros. */
export default function QualitySummaryCard({ wsId }: { wsId: string }) {
  const { data } = useQuery({
    queryKey: keys.qualitySummary(wsId),
    queryFn: () => api.get(`/workspaces/${wsId}/quality/summary`).then((r) => r.data),
    enabled: !!wsId,
    retry: false,
  })
  if (!data) return null
  const online = data.online_eval || {}
  const alerts = data.alert_rules || {}
  return (
    <section className="glass-panel p-5" aria-label="Run quality">
      <div className="flex items-center justify-between flex-wrap gap-2 mb-3">
        <h2 className="font-semibold flex items-center gap-2">
          <ClipboardCheckIcon size={16} /> Run quality
        </h2>
        <Link to="/quality" className="text-sm text-primary-400 hover:text-primary-300">
          Open Review Queue
        </Link>
      </div>
      <div className="flex items-center gap-6 flex-wrap text-sm text-surface-300">
        <span>
          Pending annotations: <strong className="text-surface-100">{data.pending_annotations ?? 0}</strong>
        </span>
        <span>
          Online judge:{' '}
          <strong className="text-surface-100">
            {online.enabled
              ? online.average_score != null
                ? `${Number(online.average_score).toFixed(2)} average (${online.scored_count} scored)`
                : 'on, no scores yet'
              : 'off'}
          </strong>
        </span>
        <span>
          Alert rules: <strong className="text-surface-100">{alerts.enabled ?? 0} on</strong>
          {alerts.last_fired_at ? `, last fired ${new Date(alerts.last_fired_at).toLocaleString()}` : ''}
        </span>
      </div>
    </section>
  )
}
