import type { ComponentType } from 'react'

// The one map from page name to its chunk. App.tsx builds every lazy
// route component from this map, and preloadPage warms the same chunks,
// so a preloaded chunk is exactly the chunk the navigation renders
// (Vite dedupes by resolved module, no double download). A preload
// that fails (renamed page, offline) is swallowed: the real navigation
// still loads through lazyWithRetry with its own retry.
export const pageImporters: Record<
  string,
  () => Promise<{ default: ComponentType<unknown> }>
> = {
  register: () => import('@/pages/Register'),
  verifyEmail: () => import('@/pages/VerifyEmail'),
  forgotPassword: () => import('@/pages/ForgotPassword'),
  dashboard: () => import('@/pages/Dashboard'),
  workspaces: () => import('@/pages/Workspaces'),
  workspaceDetail: () => import('@/pages/WorkspaceDetail'),
  agents: () => import('@/pages/Agents'),
  agentDetail: () => import('@/pages/AgentDetail'),
  workflows: () => import('@/pages/Workflows'),
  workflowDetail: () => import('@/pages/WorkflowDetail'),
  workflowForm: () => import('@/pages/WorkflowForm'),
  tools: () => import('@/pages/Tools'),
  prompts: () => import('@/pages/Prompts'),
  secrets: () => import('@/pages/Secrets'),
  artifacts: () => import('@/pages/Artifacts'),
  memory: () => import('@/pages/Memory'),
  mcp: () => import('@/pages/MCPGateway'),
  connectors: () => import('@/pages/Connectors'),
  telemetry: () => import('@/pages/Telemetry'),
  graphs: () => import('@/pages/ExecutionGraphs'),
  providers: () => import('@/pages/Providers'),
  keysSecrets: () => import('@/pages/KeysSecrets'),
  terms: () => import('@/pages/Terms'),
  privacy: () => import('@/pages/Privacy'),
  gallery: () => import('@/pages/Gallery'),
  budget: () => import('@/pages/Budget'),
  webhookDebugger: () => import('@/pages/WebhookDebugger'),
  evaluations: () => import('@/pages/Evaluations'),
  abTesting: () => import('@/pages/ABTesting'),
  admin: () => import('@/pages/Admin'),
  iac: () => import('@/pages/IaC'),
  setup: () => import('@/pages/Setup'),
  inviteAccept: () => import('@/pages/InviteAccept'),
  invites: () => import('@/pages/Invites'),
  orchestrators: () => import('@/pages/Orchestrators'),
  teams: () => import('@/pages/Teams'),
  playground: () => import('@/pages/Playground'),
  settings: () => import('@/pages/Settings'),
}

// Sidebar paths to the page they open. Workspace-scoped twins
// (/workspaces/:id/prompts) strip to the same base path.
const PATH_TO_PAGE: Record<string, string> = {
  '/': 'dashboard',
  '/dashboard': 'dashboard',
  '/workspaces': 'workspaces',
  '/agents': 'agents',
  '/teams': 'teams',
  '/orchestrators': 'orchestrators',
  '/workflows': 'workflows',
  '/prompts': 'prompts',
  '/tools': 'tools',
  '/mcp': 'mcp',
  '/connectors': 'connectors',
  '/memory': 'memory',
  '/artifacts': 'artifacts',
  '/graphs': 'graphs',
  '/telemetry': 'telemetry',
  '/playground': 'playground',
  '/gallery': 'gallery',
  '/providers': 'providers',
  '/keys': 'keysSecrets',
  '/secrets': 'secrets',
  '/budget': 'budget',
  '/settings': 'settings',
  '/admin': 'admin',
  '/invites': 'invites',
  '/evaluations': 'evaluations',
  '/ab-testing': 'abTesting',
  '/iac': 'iac',
  '/webhook-debugger': 'webhookDebugger',
}

/** Warm the chunk for a sidebar path, best effort. Safe to call on
 * hover/focus: a failed preload never throws and never blocks the
 * navigation that follows it. */
export function preloadPage(pathname: string): void {
  const normalized = pathname.replace(/^\/workspaces\/[^/]+/, '') || '/'
  const page = PATH_TO_PAGE[normalized]
  if (!page) return
  const importer = pageImporters[page]
  if (!importer) return
  void importer().catch(() => {})
}

// The pages a guest or new user opens first, warmed on idle after the
// first paint so a sidebar click after landing finds the chunk already
// cached. Four chunks, not all 37: the whole app used to preload at
// boot and cost 1.62 MB before first paint.
export const IDLE_PRELOAD_PATHS = ['/prompts', '/agents', '/workflows', '/tools']

export function preloadIdlePages(): void {
  const run = () => IDLE_PRELOAD_PATHS.forEach(preloadPage)
  if (typeof window === 'undefined') return
  const w = window as unknown as {
    requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => void
  }
  if (typeof w.requestIdleCallback === 'function') {
    w.requestIdleCallback(run, { timeout: 5000 })
  } else {
    window.setTimeout(run, 2000)
  }
}
