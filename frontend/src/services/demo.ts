import api from '@/services/api'
import { buildDemoChatStreamUrl, openStream } from '@/api/streaming'

export interface DemoAgent {
  id: string
  name: string
  description: string | null
  model_provider: string
  model_name: string
  try_samples?: string[]
}

export interface DemoWorkspace {
  id: string
  name: string
  slug: string
  description: string | null
  is_demo: boolean
  counts: {
    agents: number
    workflows: number
    prompts: number
    tools: number
    memory_entries: number
    artifacts: number
  }
  published_agents: DemoAgent[]
}

/** Public: fetch (and first-visit seed) the demo workspace. */
export async function fetchDemoWorkspace(): Promise<DemoWorkspace> {
  const { data } = await api.get('/demo/workspace')
  return data
}

export interface DemoChatMessage {
  role: 'user' | 'assistant'
  content: string
}

/** Public, capped guest chat with one published demo agent.
 * Remaining counts come back in response headers when the server sends
 * them (5/min, 20/hr per visitor by default).
 *
 * Streams over SSE (#466): provider chunks reach onDelta as they
 * arrive instead of one blob after a long Thinking..., and the
 * terminal event carries run id + usage for completed, failed and
 * paused runs alike, so the chat receipt never disagrees with the
 * dashboard spend. A failed or paused run resolves with status and
 * error set (partial content kept); only a request that never
 * started (cap, no key, offline) rejects, axios-shaped so callers
 * keep one error path. */
export interface DemoChatResult {
  choices: { message: { content: string } }[]
  run_id?: string | null
  usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; duration_ms?: number | null }
  cost_usd?: number
  duration_ms?: number | null
  remainingMinute?: number
  remainingHour?: number
  status?: string
  error?: string
}

export async function demoChat(
  agentId: string,
  messages: DemoChatMessage[],
  apiKey?: string,
  signal?: AbortSignal,
  onDelta?: (content: string) => void,
  onRunId?: (runId: string) => void,
): Promise<DemoChatResult> {
  const resp = await openStream(
    buildDemoChatStreamUrl(),
    { agent_id: agentId, messages, stream: true },
    signal,
    apiKey ? { 'X-Demo-Api-Key': apiKey } : undefined,
  )
  if (!resp) {
    const err: Error & { response?: { status: number; data: { detail?: string } } } =
      new Error('Demo chat could not reach the server. Check your connection and try again.')
    err.response = { status: 0, data: { detail: err.message } }
    throw err
  }
  // Number(null) is 0, so a missing header used to read as "0 left".
  // Parse only a present header; the terminal event below carries
  // the post-message counts and wins over these (#560).
  const headerCount = (name: string) => {
    const raw = resp.headers?.get(name)
    if (raw == null || raw.trim() === '') return undefined
    const n = Number(raw)
    return Number.isFinite(n) ? n : undefined
  }
  const remainingMinute = headerCount('x-demo-chat-remaining-minute')
  const remainingHour = headerCount('x-demo-chat-remaining-hour')
  const remaining = {
    ...(remainingMinute != null ? { remainingMinute } : {}),
    ...(remainingHour != null ? { remainingHour } : {}),
  }
  if (!resp.ok || !resp.body) {
    let detail: string | undefined
    try {
      detail = (await resp.json())?.detail
    } catch { /* non-JSON error body: status alone still reads */ }
    const err: Error & { response?: { status: number; data: { detail?: string } } } =
      new Error(detail || `Demo chat failed (HTTP ${resp.status})`)
    err.response = { status: resp.status, data: { detail } }
    throw err
  }
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let content = ''
  interface StreamEvent {
    type?: string
    run_id?: string
    content?: string
    output?: string
    status?: string
    error?: string
    usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number; cost_usd?: number; duration_ms?: number | null }
    duration_ms?: number | null
    remaining_minute?: number
    remaining_hour?: number
  }
  let terminal: StreamEvent | null = null
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const frames = buffer.split('\n\n')
    buffer = frames.pop() ?? ''
    for (const frame of frames) {
      const line = frame.split('\n').find((l) => l.startsWith('data:'))
      if (!line) continue
      let payload: StreamEvent
      try {
        payload = JSON.parse(line.slice(5).trim())
      } catch {
        continue
      }
      if (payload.run_id) onRunId?.(payload.run_id)
      if (payload.type === 'model_delta' && payload.content) {
        content += payload.content
        onDelta?.(payload.content)
      } else if (
        payload.type === 'run_completed' ||
        payload.type === 'run_failed' ||
        payload.type === 'run_paused'
      ) {
        terminal = payload
      }
    }
  }
  if (!terminal) {
    const err: Error & { response?: { status: number; data: { detail?: string } } } =
      new Error('Demo chat stream ended before the run finished. Try again.')
    err.response = { status: 502, data: { detail: err.message } }
    throw err
  }
  const usage = terminal.usage || {}
  return {
    choices: [{ message: { content: terminal.output || content } }],
    run_id: terminal.run_id ?? null,
    usage: {
      prompt_tokens: usage.prompt_tokens,
      completion_tokens: usage.completion_tokens,
      total_tokens: usage.total_tokens,
      duration_ms: usage.duration_ms ?? terminal.duration_ms,
    },
    cost_usd: usage.cost_usd,
    duration_ms: terminal.duration_ms ?? usage.duration_ms,
    status: terminal.status || (terminal.type === 'run_completed' ? 'completed' : 'failed'),
    error: terminal.error,
    ...remaining,
    // Post-message quota from the terminal event beats the response
    // headers, which are set before the run and can be stripped or
    // stale by the time the reply lands (#560).
    ...(terminal.remaining_minute != null ? { remainingMinute: terminal.remaining_minute } : {}),
    ...(terminal.remaining_hour != null ? { remainingHour: terminal.remaining_hour } : {}),
  }
}

export interface SetupStatus {
  setup_required: boolean
  setup_available: boolean
  setup_completed: boolean
  setup_token_required: boolean
  mode: string
  auth_mode: string
  storage_backend: string
  /** Local email/password auth is available (no Firebase project, or first-admin mode). */
  local_auth_available: boolean
  /** A Firebase project is configured (Google sign-in / Firebase email auth work). */
  firebase_configured: boolean
  registration_open: boolean
  guest_enabled: boolean
  demo_enabled: boolean
  gallery_public: boolean
  default_provider: string
  default_model: string
  password_min_length?: number
  session_timeout_hours?: number
  max_sessions_per_user?: number
  instance_name?: string
  instance_tagline?: string
  /** Single sign-on is enabled in settings (button shows when also configured). */
  sso_enabled?: boolean
  /** Single sign-on is fully configured and can log someone in. */
  sso_configured?: boolean
  /** The instance requires two-factor auth at next sign-in. */
  require_2fa?: boolean
  /** Mail can send right now (Settings, Email or complete SMTP env, not demo). */
  email_enabled?: boolean
  /** Demo/hosted deployment: the hosted free tier exists only here. */
  hosted_mode?: boolean
  hosted_signup_open?: boolean
  hosted_waitlist_open?: boolean
  turnstile_site_key?: string
}

/** Public: first-run setup state + public deployment flags. */
export async function fetchSetupStatus(): Promise<SetupStatus> {
  const { data } = await api.get('/admin/setup/status')
  return data
}

export interface DeploymentSetting {
  value: string | number | boolean
  source: 'env' | 'file' | 'saved' | 'default' | 'local-mode'
  locked: boolean
}

export interface DeploymentSettingsResponse {
  mode: string
  mode_source: 'env' | 'saved' | 'default'
  mode_change_note: string
  auth_mode: string
  storage_backend: string
  persistent_config: boolean
  setup_completed: boolean
  admin_email: string | null
  settings: Record<string, DeploymentSetting>
  audit: { action: string; actor: string; at: string; detail: Record<string, unknown> }[]
}

export async function fetchDeploymentSettings(): Promise<DeploymentSettingsResponse> {
  const { data } = await api.get('/admin/settings')
  return data
}

export async function saveDeploymentSettings(
  updates: Record<string, string | number | boolean>,
): Promise<void> {
  await api.patch('/admin/settings', updates)
}

/** Superuser: download the effective config, secrets redacted. */
export async function exportSettings(): Promise<Record<string, unknown>> {
  const { data } = await api.get('/admin/settings/export')
  return data
}

export async function runSetup(body: {
  admin_email: string
  admin_name?: string
  mode?: string
  setup_token?: string
  settings: Record<string, string | number | boolean>
  id_token?: string
}): Promise<{ admin_email: string; claimed: boolean; message: string; locked_keys_skipped?: string[] }> {
  const { data } = await api.post('/admin/setup', body)
  return data
}
