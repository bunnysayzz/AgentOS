import api from '@/services/api'

export interface DemoAgent {
  id: string
  name: string
  description: string | null
  model_provider: string
  model_name: string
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
 * them (5/min, 20/hr per visitor by default). */
export async function demoChat(
  agentId: string,
  messages: DemoChatMessage[],
  apiKey?: string,
  signal?: AbortSignal,
): Promise<{
  choices: { message: { content: string } }[]
  run_id?: string | null
  usage?: { prompt_tokens?: number; completion_tokens?: number; total_tokens?: number }
  cost_usd?: number
  remainingMinute?: number
  remainingHour?: number
}> {
  const headers = apiKey ? { 'X-Demo-Api-Key': apiKey } : undefined
  const resp = await api.post('/demo/chat', { agent_id: agentId, messages }, { headers, signal })
  const remainingMinute = Number(resp.headers?.['x-demo-chat-remaining-minute'])
  const remainingHour = Number(resp.headers?.['x-demo-chat-remaining-hour'])
  return {
    ...resp.data,
    ...(Number.isFinite(remainingMinute) ? { remainingMinute } : {}),
    ...(Number.isFinite(remainingHour) ? { remainingHour } : {}),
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
