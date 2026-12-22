import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { PlusIcon } from '@/components/Icons'
import api from '@/services/api'
import { toast } from '@/stores/toastStore'
import { apiErrorMessage } from '@/types/api'
import { keys } from '@/api/keys'
import { CRON_PRESETS } from '@/components/cronPresets'

export interface RunSchedule {
  id: string
  target_type: 'agent' | 'team' | 'orchestrator'
  target_id: string
  target_name?: string | null
  input: string
  schedule_type: 'once' | 'cron'
  run_at?: string | null
  cron?: string | null
  timezone: string
  next_run_at?: string | null
  next_runs?: string[]
  overlap_policy?: 'parallel' | 'skip' | 'queue'
  queued_overlap?: boolean
  enabled: boolean
  last_run_at?: string | null
  last_run_id?: string | null
  run_count: number
  last_error?: string | null
  created_at: string
}

const TIMEZONES = [
  'UTC',
  'Asia/Kolkata',
  'America/New_York',
  'America/Chicago',
  'America/Los_Angeles',
  'Europe/London',
  'Europe/Berlin',
  'Asia/Dubai',
  'Asia/Singapore',
  'Asia/Tokyo',
  'Australia/Sydney',
]

function formatWhen(iso: string | null | undefined): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString()
}

export default function RunSchedules({
  wsId,
  targetType,
  targetId,
  targetName,
}: {
  wsId: string
  targetType: 'agent' | 'team' | 'orchestrator'
  targetId: string
  targetName?: string
}) {
  const qc = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [input, setInput] = useState('')
  const [scheduleType, setScheduleType] = useState<'once' | 'cron'>('once')
  const [runAt, setRunAt] = useState('')
  const [cron, setCron] = useState('0 9 * * *')
  const [timezone, setTimezone] = useState('UTC')
  const [overlapPolicy, setOverlapPolicy] = useState<'parallel' | 'skip' | 'queue'>('skip')

  const queryKey = keys.runSchedules(wsId, targetType, targetId)
  const { data, isLoading } = useQuery({
    queryKey,
    queryFn: () =>
      api
        .get(`/workspaces/${wsId}/schedules`, {
          params: { target_type: targetType, target_id: targetId },
        })
        .then((r) => r.data),
    enabled: !!wsId && !!targetId,
  })
  const schedules: RunSchedule[] = Array.isArray(data?.schedules) ? data.schedules : []

  const invalidate = () => qc.invalidateQueries({ queryKey })

  const { mutate: create, isPending: creating } = useMutation({
    mutationFn: () => {
      const body: Record<string, unknown> = {
        target_type: targetType,
        target_id: targetId,
        input: input.trim(),
        schedule_type: scheduleType,
        timezone,
        overlap_policy: overlapPolicy,
      }
      if (scheduleType === 'once') {
        body.run_at = new Date(runAt).toISOString()
      } else {
        body.cron = cron.trim()
      }
      return api.post(`/workspaces/${wsId}/schedules`, body).then((r) => r.data)
    },
    onSuccess: () => {
      invalidate()
      setShowCreate(false)
      setInput('')
      setRunAt('')
      toast.success('Schedule created', 'The run will start on its own from now on.')
    },
    onError: (err: unknown) => toast.error('Could not create schedule', apiErrorMessage(err)),
  })

  const { mutate: toggle } = useMutation({
    mutationFn: (s: RunSchedule) =>
      api.patch(`/workspaces/${wsId}/schedules/${s.id}`, { enabled: !s.enabled }).then((r) => r.data),
    onSuccess: invalidate,
    onError: (err: unknown) => toast.error('Could not update schedule', apiErrorMessage(err)),
  })

  const { mutate: runNow } = useMutation({
    mutationFn: (s: RunSchedule) =>
      api.post(`/workspaces/${wsId}/schedules/${s.id}/run-now`).then((r) => r.data),
    onSuccess: () => {
      invalidate()
      toast.success('Run started', 'The scheduled run started now as a manual run.')
    },
    onError: (err: unknown) => toast.error('Could not start run', apiErrorMessage(err)),
  })

  const { mutate: remove } = useMutation({
    mutationFn: (s: RunSchedule) =>
      api.delete(`/workspaces/${wsId}/schedules/${s.id}`).then((r) => r.data),
    onSuccess: invalidate,
    onError: (err: unknown) => toast.error('Could not delete schedule', apiErrorMessage(err)),
  })

  const canCreate =
    input.trim() !== '' &&
    (scheduleType === 'cron' ? cron.trim() !== '' : runAt !== '')

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h3 className="font-medium">Schedules</h3>
        <button
          type="button"
          className="btn-secondary flex items-center gap-2 text-sm py-1.5 px-3"
          onClick={() => setShowCreate((v) => !v)}
        >
          <PlusIcon size={14} /> New schedule
        </button>
      </div>
      <p className="text-sm text-[var(--hatch-widget-muted)]">
        Run {targetName ? `"${targetName}"` : `this ${targetType}`} on a time or on a
        recurring schedule. Scheduled runs are traced exactly like manual runs.
      </p>

      {showCreate && (
        <div className="rounded-xl border border-[var(--hatch-widget-border)] p-4 space-y-3">
          <div>
            <label className="block text-sm font-medium mb-1.5">What should it do?</label>
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="e.g. Summarize the inbox and post the digest."
              rows={2}
              className="input-field w-full"
            />
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setScheduleType('once')}
              className={scheduleType === 'once' ? 'btn-primary text-sm' : 'btn-secondary text-sm'}
            >
              One time
            </button>
            <button
              type="button"
              onClick={() => setScheduleType('cron')}
              className={scheduleType === 'cron' ? 'btn-primary text-sm' : 'btn-secondary text-sm'}
            >
              Recurring
            </button>
          </div>
          {scheduleType === 'once' ? (
            <div>
              <label className="block text-sm font-medium mb-1.5">Run at</label>
              <input
                type="datetime-local"
                value={runAt}
                onChange={(e) => setRunAt(e.target.value)}
                className="input-field w-full"
              />
            </div>
          ) : (
            <>
              <div>
                <label className="block text-sm font-medium mb-1.5">Cron expression</label>
                <input
                  type="text"
                  value={cron}
                  onChange={(e) => setCron(e.target.value)}
                  placeholder="0 9 * * 1-5"
                  className="input-field w-full font-mono"
                />
                <p className="mt-1 text-xs text-[var(--hatch-widget-muted)]">
                  minute hour day month weekday, e.g. 0 9 * * 1-5 is weekdays at 9am.
                </p>
              </div>
              <div className="flex flex-wrap gap-2">
                {CRON_PRESETS.map((p) => (
                  <button
                    key={p.cron}
                    type="button"
                    onClick={() => setCron(p.cron)}
                    className="chip hover:bg-surface-700"
                  >
                    {p.label}
                  </button>
                ))}
              </div>
            </>
          )}
          <div>
            <label className="block text-sm font-medium mb-1.5">Timezone</label>
            <select
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className="input-field w-full"
            >
              {TIMEZONES.map((tz) => (
                <option key={tz} value={tz}>{tz}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-sm font-medium mb-1.5">If the previous run is still going</label>
            <select
              value={overlapPolicy}
              onChange={(e) => setOverlapPolicy(e.target.value as 'parallel' | 'skip' | 'queue')}
              className="input-field w-full"
            >
              <option value="skip">Skip this run</option>
              <option value="queue">Queue one run for when it finishes</option>
              <option value="parallel">Run anyway, in parallel</option>
            </select>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => setShowCreate(false)}
              className="btn-secondary"
            >
              Cancel
            </button>
            <button
              type="button"
              onClick={() => create()}
              disabled={!canCreate || creating}
              className="btn-primary"
            >
              {creating ? 'Creating...' : 'Create schedule'}
            </button>
          </div>
        </div>
      )}

      {isLoading ? (
        <p className="text-sm text-[var(--hatch-widget-muted)]">Loading schedules...</p>
      ) : schedules.length === 0 ? (
        <p className="text-sm text-[var(--hatch-widget-muted)]">
          No schedules yet. Create one to run this {targetType} without being here.
        </p>
      ) : (
        <ul className="space-y-2">
          {schedules.map((s) => (
            <li
              key={s.id}
              className="rounded-xl border border-[var(--hatch-widget-border)] p-3 text-sm"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="font-medium break-words">{s.input}</p>
                  <p className="text-xs text-[var(--hatch-widget-muted)]">
                    {s.schedule_type === 'once'
                      ? `Once at ${formatWhen(s.run_at)}`
                      : `Every ${s.cron} (${s.timezone})`}
                    {' · '}Next: {formatWhen(s.next_run_at)}
                    {s.overlap_policy && s.overlap_policy !== 'parallel' && ` · Overlap: ${s.overlap_policy}`}
                    {s.queued_overlap && ' · One run queued'}
                    {' · '}Runs: {s.run_count}
                    {s.last_run_at && ` · Last: ${formatWhen(s.last_run_at)}`}
                    {!s.enabled && ' · Disabled'}
                  </p>
                  {(s.next_runs || []).length > 1 && (
                    <p className="text-xs text-[var(--hatch-widget-muted)] mt-1">
                      Next runs ({s.timezone}): {(s.next_runs || []).map((n) => formatWhen(n)).join(' · ')}
                    </p>
                  )}
                  {s.last_error && (
                    <p className="text-xs text-red-600 mt-1">{s.last_error}</p>
                  )}
                </div>
                <div className="flex shrink-0 gap-1">
                  <button
                    type="button"
                    onClick={() => runNow(s)}
                    disabled={!s.enabled}
                    className="btn-secondary text-xs py-1 px-2"
                    title="Run now"
                  >
                    Run now
                  </button>
                  <button
                    type="button"
                    onClick={() => toggle(s)}
                    className="btn-secondary text-xs py-1 px-2"
                  >
                    {s.enabled ? 'Disable' : 'Enable'}
                  </button>
                  <button
                    type="button"
                    onClick={() => remove(s)}
                    className="btn-secondary text-xs py-1 px-2"
                    title="Delete schedule"
                  >
                    Delete
                  </button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
