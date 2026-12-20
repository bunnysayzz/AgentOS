import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { DownloadIcon, PauseIcon, PlayIcon, ScrollTextIcon } from '@/components/Icons'
import PageHeader from '@/components/PageHeader'
import EmptyState from '@/components/EmptyState'
import { exportLogs, fetchLogStats, fetchLogTail, type LogEvent } from '@/api/logs'
import { cn } from '@/utils/cn'
import { keys } from '@/api/keys'
import { useIsGuest } from '@/utils/guest'

const LEVELS = ['', 'debug', 'info', 'warning', 'error', 'critical']
const COMPONENTS = ['', 'app', 'runs', 'audit', 'logs', 'providers', 'tools', 'approvals', 'budget']

function severityClass(severity: string) {
  return cn(
    'inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border shrink-0',
    severity === 'error' || severity === 'critical'
      ? 'text-red-400 bg-red-500/10 border-red-500/20'
      : severity === 'warning'
        ? 'text-amber-400 bg-amber-500/10 border-amber-500/20'
        : 'text-sky-400 bg-sky-500/10 border-sky-500/20',
  )
}

export default function Logs() {
  const isGuest = useIsGuest()
  const [severity, setSeverity] = useState('')
  const [component, setComponent] = useState('')
  const [search, setSearch] = useState('')
  const [runId, setRunId] = useState('')
  const [agentId, setAgentId] = useState('')
  const [paused, setPaused] = useState(false)
  const [events, setEvents] = useState<LogEvent[]>([])
  const cursorRef = useRef<string | undefined>(undefined)
  const filtersRef = useRef({ severity, component, search, run_id: runId, agent_id: agentId })
  filtersRef.current = { severity, component, search, run_id: runId, agent_id: agentId }

  const { data: stats } = useQuery({
    queryKey: keys.logStats,
    queryFn: fetchLogStats,
    refetchInterval: paused ? false : 10000,
  })

  useEffect(() => {
    cursorRef.current = undefined
    setEvents([])
  }, [severity, component, search, runId, agentId])

  useEffect(() => {
    if (paused) return
    let cancelled = false
    const tick = async () => {
      try {
        const data = await fetchLogTail(filtersRef.current, cursorRef.current)
        if (cancelled) return
        if (data.cursor) cursorRef.current = data.cursor
        if (data.events.length) {
          setEvents((prev) => {
            const seen = new Set(prev.map((e) => e.event_id))
            const fresh = data.events.filter((e) => !seen.has(e.event_id))
            return [...prev, ...fresh].slice(-500)
          })
        }
      } catch {
        // Tail keeps polling, a transient failure shows as no new rows.
      }
    }
    void tick()
    const timer = window.setInterval(tick, 2000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [paused, severity, component, search, runId, agentId])

  const dropped = (stats?.sinks ?? []).reduce((sum, s) => sum + (s.counters?.dropped ?? 0), 0)
  const dead = stats?.dead_letters ?? 0

  return (
    <div className="space-y-6 min-w-0">
      <PageHeader
        title="Logs"
        subtitle="Live tail from the local store. Polling every 2 seconds, external sinks receive the same events."
      />

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {[
          { label: 'Events 24h', value: String(stats?.events_24h ?? 0) },
          { label: 'GB per day estimate', value: String(stats?.gb_per_day_estimate ?? 0) },
          { label: 'Dropped', value: String(dropped) },
          { label: 'Dead letters', value: String(dead) },
        ].map((card) => (
          <div key={card.label} className="card p-4 min-w-0">
            <p className="text-[11px] uppercase tracking-wide text-surface-500">{card.label}</p>
            <p className="text-xl font-semibold mt-1 truncate">{card.value}</p>
          </div>
        ))}
      </div>

      {(stats?.alerts ?? []).map((alert) => (
        <div key={alert.rule + alert.message} className="card p-3 text-sm text-amber-300">
          {alert.message}
        </div>
      ))}

      {(stats?.sinks ?? []).length > 0 && (
        <div className="flex flex-wrap gap-2">
          {stats!.sinks.map((sink) => (
            <span key={sink.id} className="chip text-xs">
              {sink.name} ({sink.type}): {sink.health}, queue {sink.queue_depth},
              delivered {sink.counters.delivered}, dropped {sink.counters.dropped}
            </span>
          ))}
        </div>
      )}

      <div className="card p-4 space-y-3">
        <div className="flex flex-wrap gap-2 items-center">
          <button type="button" className="btn-secondary text-xs" onClick={() => setPaused((p) => !p)}>
            {paused ? <PlayIcon size={14} /> : <PauseIcon size={14} />}
            {paused ? 'Resume tail' : 'Pause tail'}
          </button>
          <span className="text-xs text-surface-500">Polling tail (2s)</span>
          <div className="flex-1" />
          {!isGuest && (
            <>
              <button type="button" className="btn-secondary text-xs"
                onClick={() => void exportLogs(filtersRef.current, 'jsonl')}>
                <DownloadIcon size={14} /> JSONL
              </button>
              <button type="button" className="btn-secondary text-xs"
                onClick={() => void exportLogs(filtersRef.current, 'csv')}>
                <DownloadIcon size={14} /> CSV
              </button>
            </>
          )}
        </div>
        <div className="grid grid-cols-2 md:grid-cols-5 gap-2">
          <select aria-label="Level" className="select-field" value={severity}
            onChange={(e) => setSeverity(e.target.value)}>
            {LEVELS.map((level) => (
              <option key={level} value={level}>{level || 'All levels'}</option>
            ))}
          </select>
          <select aria-label="Component" className="select-field" value={component}
            onChange={(e) => setComponent(e.target.value)}>
            {COMPONENTS.map((name) => (
              <option key={name} value={name}>{name || 'All components'}</option>
            ))}
          </select>
          <input aria-label="Search" className="input-field" placeholder="Search message"
            value={search} onChange={(e) => setSearch(e.target.value)} />
          <input aria-label="Run id" className="input-field" placeholder="Run id"
            value={runId} onChange={(e) => setRunId(e.target.value)} />
          <input aria-label="Agent id" className="input-field" placeholder="Agent id"
            value={agentId} onChange={(e) => setAgentId(e.target.value)} />
        </div>

        {events.length === 0 ? (
          <EmptyState icon={<ScrollTextIcon size={28} />} title="No log events yet"
            description="Run an agent or wait for app activity. Events land here as they happen." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-[10px] uppercase tracking-wider text-surface-500">
                  <th className="px-3 py-2">Time</th>
                  <th className="px-3 py-2">Level</th>
                  <th className="px-3 py-2">Component</th>
                  <th className="px-3 py-2">Event</th>
                  <th className="px-3 py-2">Message</th>
                </tr>
              </thead>
              <tbody>
                {[...events].reverse().map((event) => (
                  <tr key={event.event_id} className="border-t border-surface-800">
                    <td className="px-3 py-2 whitespace-nowrap text-surface-400">
                      {new Date(event.occurred_at).toLocaleTimeString()}
                    </td>
                    <td className="px-3 py-2"><span className={severityClass(event.severity)}>{event.severity}</span></td>
                    <td className="px-3 py-2 whitespace-nowrap">{event.component}</td>
                    <td className="px-3 py-2 whitespace-nowrap font-mono text-xs">{event.event_type}</td>
                    <td className="px-3 py-2 break-words min-w-[200px]">{event.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
