import api from '@/services/api'

export interface LogEvent {
  event_id: string
  event_type: string
  occurred_at: string
  severity: string
  component: string
  workspace_id?: string | null
  agent_id?: string | null
  run_id?: string | null
  tool_name?: string | null
  provider?: string | null
  message: string
  capture_level: string
  plane: string
  attributes?: Record<string, unknown>
}

export interface LogSink {
  id: string
  name: string
  type: string
  enabled: boolean
  level: string
  sampling_rate: number
  retention_days: number
  daily_byte_cap: number
  config: Record<string, string>
  source: string
  has_secret: boolean
  health: string
  last_test_at?: string | null
  last_error?: string | null
  last_delivered_at?: string | null
  bytes_today: number
  gb_today_estimate: number
  queue_depth: number
  counters: { dropped: number; rejected: number; dead: number; delivered: number; sampled: number }
  capabilities: { native_tail: boolean; full_text: boolean; aggregations: boolean }
}

export interface LogStats {
  events_24h: number
  bytes_24h: number
  gb_per_day_estimate: number
  by_severity: Record<string, number>
  by_component: Record<string, number>
  dead_letters: number
  sinks: LogSink[]
  alerts: { rule: string; severity: string; message: string; sink_id?: string }[]
  env_sinks_active: boolean
  env_override_warning?: string | null
  capture: string
  retention_days: number
}

export interface LogFilters {
  severity?: string
  component?: string
  search?: string
  run_id?: string
  agent_id?: string
}

function params(filters: LogFilters, extra: Record<string, string> = {}) {
  const out: Record<string, string> = { ...extra }
  for (const [key, value] of Object.entries(filters)) {
    if (value) out[key] = value
  }
  return out
}

export async function fetchLogTail(filters: LogFilters, cursor?: string) {
  const { data } = await api.get('/logs/tail', {
    params: params(filters, cursor ? { cursor } : {}),
  })
  return data as { events: LogEvent[]; cursor: string | null; tail_mode: string; total: number }
}

export async function fetchLogStats() {
  const { data } = await api.get('/logs/stats')
  return data as LogStats
}

export async function fetchLogSinks() {
  const { data } = await api.get('/logs/sinks')
  return data as { sinks: LogSink[]; env_sinks_active: boolean; env_override_warning?: string | null; sink_types: string[] }
}

export async function createLogSink(payload: Record<string, unknown>) {
  const { data } = await api.post('/logs/sinks', payload)
  return data as LogSink
}

export async function updateLogSink(id: string, payload: Record<string, unknown>) {
  const { data } = await api.patch(`/logs/sinks/${id}`, payload)
  return data as LogSink
}

export async function deleteLogSink(id: string) {
  await api.delete(`/logs/sinks/${id}`)
}

export async function testLogSink(id: string) {
  const { data } = await api.post(`/logs/sinks/${id}/test`)
  return data as { ok: boolean; error?: string | null; health: string; note: string }
}

export async function replayDeadLetters() {
  const { data } = await api.post('/logs/deadletter/replay')
  return data as { replayed: number; delivered: number }
}

export async function exportLogs(filters: LogFilters, format: 'jsonl' | 'csv') {
  const { data } = await api.get('/logs/export', {
    params: params(filters, { format }),
    responseType: 'blob',
  })
  const url = URL.createObjectURL(data as Blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `agentos-logs.${format}`
  link.click()
  URL.revokeObjectURL(url)
}
